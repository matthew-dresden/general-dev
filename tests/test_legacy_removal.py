"""The removal of the legacy store entry of one instance, per engine kind.

Each case drives `instance_ops.remove_legacy_entry` against a stand-in for the CLI of
the kind (`tests/legacy_store_support.py`), which keeps its store in memory, so a second
run sees what the first left. The names come from `devcontainer_config.legacy`: no case
spells one, and the look-alike entries each store is seeded with are made from them.

What the cases pin, for every kind: the entry is removed when it is there and reported
absent when it is not, the second run of a removal succeeds, a real failure stops with
its cause and is never read as an absent entry, only the one entry named is ever
addressed, and no other kind's CLI is needed.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from devcontainer_config import certs, instances
from legacy_store_support import (
    AWS_ACCESS_DENIED,
    AWS_FAILURE_QUOTING_A_404,
    AWS_FAILURE_QUOTING_NOT_FOUND,
    AWS_FAILURE_WITH_A_NOTFOUND_CODE,
    AWS_THROTTLED,
    AZ_FAILURE_QUOTING_A_404,
    AZ_FAILURE_QUOTING_NOT_FOUND,
    AZ_FAILURE_WITH_A_NOTFOUND_CODE,
    AZ_FORBIDDEN,
    AZ_NOT_LOGGED_IN,
    GCP_PERMISSION_DENIED,
    FakeAws,
    FakeAz,
    FakeGcloud,
    instance_name,
    point_docker_config_at,
    seed_instance,
    write_azure_record,
    write_gcp_record,
)

_EC2 = instances.ENGINE_KIND_EC2
_AZURE = instances.ENGINE_KIND_AZURE
_GCP = instances.ENGINE_KIND_GCP
_SSH = instances.ENGINE_KIND_SSH


def _ops() -> ModuleType:
    module = importlib.import_module("devcontainer_config.instance_ops")
    assert hasattr(module, "remove_legacy_entry"), (
        "instance_ops has no remove_legacy_entry: nothing removes a legacy store entry"
    )
    return module


def _entry(kind: str) -> Any:
    return importlib.import_module("devcontainer_config.legacy").ENTRIES[kind]


def _name_of(kind: str, scope: str) -> str:
    return str(_entry(kind).name_under(scope))


def _store_of(kind: str) -> str:
    return str(_entry(kind).store)


@pytest.fixture(autouse=True)
def _docker_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return point_docker_config_at(tmp_path, monkeypatch)


def _repository(tmp_path: Path, kind: str) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()
    name = instance_name()
    seed_instance(root, name, kind)
    return root, name


def _region() -> str:
    return f"test-{uuid.uuid4().hex[:6]}-1"


class _RunnerThatMustNotRun:
    """A Runner for a run that has to stop before it asks any CLI anything."""

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        raise AssertionError(f"no command may run: {tuple(argv)!r}")


class _RunnerWithoutTheCli:
    """A Runner for a machine that does not have the CLI installed."""

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError(2, "No such file or directory", argv[0])


# ---------------------------------------------------------------------------
# EC2: a Parameter Store parameter under the instance's prefix
# ---------------------------------------------------------------------------


def _ec2_store(name: str) -> tuple[str, set[str]]:
    """The legacy parameter and the entries beside it that must survive."""
    prefix = instances.parameter_prefix(name)
    legacy = _name_of(_EC2, prefix)
    others = {
        f"{prefix}shell.env",
        *(entry.parameter_path for entry in certs.publication_set(name)),
        f"{legacy}.bak",
        legacy[:-1],
        f"{prefix}x-{legacy.removeprefix(prefix)}",
        _name_of(_EC2, instances.parameter_prefix(f"{name}-other")),
    }
    return legacy, others


def test_ec2_removes_the_parameter_and_a_second_run_reports_it_absent(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _EC2)
    legacy, others = _ec2_store(name)
    region = _region()
    aws = FakeAws({legacy, *others})

    first = ops.remove_legacy_entry(root, name, region=region, runner=aws)
    second = ops.remove_legacy_entry(root, name, region=region, runner=aws)

    assert first.outcome == ops.LEGACY_REMOVED == "removed"
    assert second.outcome == ops.LEGACY_ABSENT == "absent"
    assert first.entry == second.entry == legacy
    assert aws.parameters == others, "the entry is gone and nothing else is"
    assert aws.regions == [region, region]
    assert first.report() == f"{_EC2}: {_store_of(_EC2)} entry {legacy}: removed"
    assert second.report() == f"{_EC2}: {_store_of(_EC2)} entry {legacy}: absent"


def test_ec2_with_nothing_to_remove_reports_absent_and_succeeds(tmp_path: Path) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _EC2)
    _, others = _ec2_store(name)
    aws = FakeAws(others)

    removal = ops.remove_legacy_entry(root, name, region=_region(), runner=aws)

    assert removal.outcome == ops.LEGACY_ABSENT
    assert aws.parameters == others


def test_ec2_addresses_only_the_exact_parameter_of_this_instance(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _EC2)
    legacy, others = _ec2_store(name)
    region = _region()
    aws = FakeAws({legacy, *others})

    ops.remove_legacy_entry(root, name, region=region, runner=aws)

    assert aws.calls == [
        ("aws", "ssm", "delete-parameter", "--name", legacy, "--region", region)
    ], "one delete of the one parameter, and no listing of the store"
    assert aws.parameters == others


@pytest.mark.parametrize(
    ("stderr", "cause"),
    [
        pytest.param(AWS_ACCESS_DENIED, "AccessDeniedException", id="access denied"),
        pytest.param(AWS_THROTTLED, "ThrottlingException", id="throttled"),
        pytest.param(AWS_FAILURE_QUOTING_A_404, "InternalFailure", id="quotes a 404"),
        pytest.param(
            AWS_FAILURE_QUOTING_NOT_FOUND, "ServiceUnavailable", id="quotes not found"
        ),
        pytest.param(
            AWS_FAILURE_WITH_A_NOTFOUND_CODE, "EndpointNotFound", id="a NotFound code"
        ),
    ],
)
def test_ec2_a_real_failure_stops_with_its_cause_and_is_never_absent(
    tmp_path: Path, stderr: str, cause: str
) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _EC2)
    legacy, others = _ec2_store(name)
    aws = FakeAws({legacy, *others}, failing_with=stderr)

    with pytest.raises(ops.LegacyRemovalError) as raised:
        ops.remove_legacy_entry(root, name, region=_region(), runner=aws)

    message = str(raised.value)
    assert isinstance(raised.value, ops.InstanceOpsError), (
        "the cli turns it into exit 1"
    )
    assert cause in message, "the cause of the failure is in the message"
    assert name in message and legacy in message, "it names the instance and the entry"
    assert aws.parameters == {legacy, *others}, "nothing was removed"


def test_ec2_a_machine_without_the_aws_cli_stops_naming_it(tmp_path: Path) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _EC2)

    with pytest.raises(ops.LegacyRemovalError, match="aws"):
        ops.remove_legacy_entry(
            root, name, region=_region(), runner=_RunnerWithoutTheCli()
        )


def test_ec2_without_a_region_stops_before_any_command_runs(tmp_path: Path) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _EC2)

    with pytest.raises(ops.LegacyRemovalError, match="region"):
        ops.remove_legacy_entry(root, name, region=None, runner=_RunnerThatMustNotRun())


# ---------------------------------------------------------------------------
# Azure: a Key Vault secret, which a delete moves to the vault's deleted state
# ---------------------------------------------------------------------------


def _azure_instance(tmp_path: Path) -> tuple[Path, str, str]:
    """A scaffolded azure instance with its address record, and its vault's name."""
    root, name = _repository(tmp_path, _AZURE)
    vault = f"vault-{uuid.uuid4().hex[:8]}"
    write_azure_record(root, name, vault)
    return root, name, vault


def _azure_store(vault: str) -> tuple[str, set[str]]:
    """The legacy secret and the secrets beside it that must survive, look-alikes
    included."""
    legacy = _name_of(_AZURE, vault)
    others = {
        "shell-env",
        *certs.AZURE_PUBLISHABLE.values(),
        f"{legacy}-old",
        f"old-{legacy}",
        legacy[:-1],
    }
    return legacy, others


def _verbs(az: FakeAz) -> list[str]:
    return [call[3] for call in az.calls]


def test_azure_removes_the_secret_and_a_second_run_finds_it_in_the_deleted_state(
    tmp_path: Path,
) -> None:
    """The vault keeps a deleted secret until it purges it, and lists no value of it.

    The second run is the case the deleted state makes: the name is reserved, the
    listing has no such secret, and that is the removal done, not a failure.
    """
    ops = _ops()
    root, name, vault = _azure_instance(tmp_path)
    legacy, others = _azure_store(vault)
    az = FakeAz(vault, {legacy, *others})

    first = ops.remove_legacy_entry(root, name, region=None, runner=az)
    second = ops.remove_legacy_entry(root, name, region=None, runner=az)

    assert first.outcome == ops.LEGACY_REMOVED
    assert second.outcome == ops.LEGACY_ABSENT
    assert first.entry == second.entry == legacy
    assert az.active == others, "no active secret but the entry is gone"
    assert az.deleted == {legacy: az.purge_date}, "deleted, and not purged"
    assert _verbs(az) == ["list", "delete", "list", "list"], (
        "the first run lists, deletes and lists again to check; the second only lists"
    )
    assert az.purge_date in first.report(), "the report says until when it is kept"
    assert second.report() == f"{_AZURE}: {_store_of(_AZURE)} entry {legacy}: absent"


def test_azure_a_secret_that_was_never_there_is_absent_and_nothing_is_deleted(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name, vault = _azure_instance(tmp_path)
    _, others = _azure_store(vault)
    az = FakeAz(vault, others)

    removal = ops.remove_legacy_entry(root, name, region=None, runner=az)

    assert removal.outcome == ops.LEGACY_ABSENT
    assert _verbs(az) == ["list"]
    assert az.active == others and az.deleted == {}


def test_azure_addresses_only_the_exact_secret_of_this_instance_vault(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name, vault = _azure_instance(tmp_path)
    legacy, others = _azure_store(vault)
    az = FakeAz(vault, {legacy, *others})

    ops.remove_legacy_entry(root, name, region=None, runner=az)

    deletes = [call for call in az.calls if call[3] == "delete"]
    assert deletes == [
        (
            "az",
            "keyvault",
            "secret",
            "delete",
            "--vault-name",
            vault,
            "--name",
            legacy,
            "--query",
            "scheduledPurgeDate",
            "--output",
            "tsv",
        )
    ], "one delete, of the one name, printing the purge date and no value"
    assert az.active == others
    assert all(call[:4] != ("az", "keyvault", "secret", "show") for call in az.calls), (
        "no secret is read"
    )


def test_azure_a_listing_that_returns_look_alikes_never_makes_one_of_them_the_entry(
    tmp_path: Path,
) -> None:
    """The filter names the entry whole, and the answer is read whole as well: a vault
    that listed every name containing it would still have only the entry removed."""
    ops = _ops()
    root, name, vault = _azure_instance(tmp_path)
    legacy, others = _azure_store(vault)

    only_look_alikes = FakeAz(
        vault, others, lists_every_name_that_contains_the_filter=True
    )
    absent = ops.remove_legacy_entry(root, name, region=None, runner=only_look_alikes)
    assert absent.outcome == ops.LEGACY_ABSENT
    assert _verbs(only_look_alikes) == ["list"], "a look-alike is never deleted"

    with_the_entry = FakeAz(
        vault, {legacy, *others}, lists_every_name_that_contains_the_filter=True
    )
    removed = ops.remove_legacy_entry(root, name, region=None, runner=with_the_entry)
    assert removed.outcome == ops.LEGACY_REMOVED
    assert with_the_entry.active == others


def test_azure_a_secret_the_vault_still_lists_after_the_delete_is_a_failure(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name, vault = _azure_instance(tmp_path)
    legacy, others = _azure_store(vault)
    az = FakeAz(vault, {legacy, *others}, keeps_listing_after_delete=True)

    with pytest.raises(ops.LegacyRemovalError, match="still listed") as raised:
        ops.remove_legacy_entry(root, name, region=None, runner=az)

    message = str(raised.value)
    assert vault in message and legacy in message and name in message


@pytest.mark.parametrize(
    "stderr",
    [
        pytest.param(AZ_FORBIDDEN, id="forbidden"),
        pytest.param(AZ_NOT_LOGGED_IN, id="not signed in"),
        pytest.param(AZ_FAILURE_QUOTING_A_404, id="quotes a 404"),
        pytest.param(AZ_FAILURE_QUOTING_NOT_FOUND, id="quotes not found"),
        pytest.param(AZ_FAILURE_WITH_A_NOTFOUND_CODE, id="a NotFound code"),
    ],
)
def test_azure_a_failure_of_the_listing_stops_with_its_cause_and_is_never_absent(
    tmp_path: Path, stderr: str
) -> None:
    ops = _ops()
    root, name, vault = _azure_instance(tmp_path)
    legacy, others = _azure_store(vault)
    az = FakeAz(vault, {legacy, *others}, failing_with=stderr)

    with pytest.raises(ops.LegacyRemovalError) as raised:
        ops.remove_legacy_entry(root, name, region=None, runner=az)

    assert stderr.splitlines()[0] in str(raised.value), "the cause is in the message"
    assert az.active == {legacy, *others}
    assert _verbs(az) == ["list"], "nothing is deleted after a listing that failed"


@pytest.mark.parametrize(
    "stderr",
    [
        pytest.param(AZ_FORBIDDEN, id="forbidden"),
        pytest.param(AZ_FAILURE_QUOTING_A_404, id="quotes a 404"),
        pytest.param(AZ_FAILURE_QUOTING_NOT_FOUND, id="quotes not found"),
        pytest.param(AZ_FAILURE_WITH_A_NOTFOUND_CODE, id="a NotFound code"),
    ],
)
def test_azure_a_failure_of_the_delete_stops_with_its_cause(
    tmp_path: Path, stderr: str
) -> None:
    ops = _ops()
    root, name, vault = _azure_instance(tmp_path)
    legacy, others = _azure_store(vault)
    az = FakeAz(vault, {legacy, *others}, delete_failing_with=stderr)

    with pytest.raises(ops.LegacyRemovalError) as raised:
        ops.remove_legacy_entry(root, name, region=None, runner=az)

    assert stderr.splitlines()[0] in str(raised.value), "the cause is in the message"
    assert az.active == {legacy, *others}
    assert _verbs(az) == ["list", "delete"], "no verification of a delete that failed"


def test_azure_a_machine_without_the_az_cli_stops_naming_it(tmp_path: Path) -> None:
    ops = _ops()
    root, name, _ = _azure_instance(tmp_path)

    with pytest.raises(ops.LegacyRemovalError, match="az"):
        ops.remove_legacy_entry(root, name, region=None, runner=_RunnerWithoutTheCli())


def test_azure_without_an_address_record_names_the_deploy_and_runs_nothing(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _AZURE)

    with pytest.raises(ops.LegacyRemovalError, match="make instance-deploy"):
        ops.remove_legacy_entry(root, name, region=None, runner=_RunnerThatMustNotRun())


# ---------------------------------------------------------------------------
# GCP: a Secret Manager secret under the instance's prefix
# ---------------------------------------------------------------------------


def _gcp_instance(tmp_path: Path) -> tuple[Path, str, str, str]:
    """A scaffolded gcp instance with its address record: the root, the instance name,
    and the project and secrets prefix the record names (neither is the name)."""
    root, name = _repository(tmp_path, _GCP)
    project = f"project-{uuid.uuid4().hex[:8]}"
    prefix = f"p{uuid.uuid4().hex[:6]}"
    write_gcp_record(root, name, project=project, prefix=prefix)
    return root, name, project, prefix


def _gcp_store(prefix: str) -> tuple[str, set[str]]:
    """The legacy secret and the secrets beside it that must survive, look-alikes
    included."""
    legacy = _name_of(_GCP, prefix)
    others = {
        *certs.gcp_instance_secret_ids(prefix),
        f"{legacy}-old",
        f"x{legacy}",
        legacy[:-1],
        _name_of(_GCP, f"{prefix}other"),
    }
    return legacy, others


def test_gcp_removes_the_secret_and_a_second_run_reports_it_absent(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name, project, prefix = _gcp_instance(tmp_path)
    legacy, others = _gcp_store(prefix)
    gcloud = FakeGcloud(project, {legacy, *others})

    first = ops.remove_legacy_entry(root, name, region=None, runner=gcloud)
    second = ops.remove_legacy_entry(root, name, region=None, runner=gcloud)

    assert first.outcome == ops.LEGACY_REMOVED
    assert second.outcome == ops.LEGACY_ABSENT
    assert first.entry == second.entry == legacy
    assert gcloud.secrets == others, "the entry is gone and nothing else is"
    assert first.report() == f"{_GCP}: {_store_of(_GCP)} entry {legacy}: removed"
    assert second.report() == f"{_GCP}: {_store_of(_GCP)} entry {legacy}: absent"


def test_gcp_addresses_only_the_exact_secret_the_record_names(tmp_path: Path) -> None:
    ops = _ops()
    root, name, project, prefix = _gcp_instance(tmp_path)
    legacy, others = _gcp_store(prefix)
    gcloud = FakeGcloud(project, {legacy, *others})

    ops.remove_legacy_entry(root, name, region=None, runner=gcloud)

    assert gcloud.calls == [
        ("gcloud", "secrets", "delete", legacy, "--project", project, "--quiet")
    ], "one delete, in the record's project, of the secret under the record's prefix"
    assert gcloud.secrets == others


def test_gcp_with_nothing_to_remove_reports_absent_and_succeeds(tmp_path: Path) -> None:
    ops = _ops()
    root, name, project, prefix = _gcp_instance(tmp_path)
    _, others = _gcp_store(prefix)
    gcloud = FakeGcloud(project, others)

    removal = ops.remove_legacy_entry(root, name, region=None, runner=gcloud)

    assert removal.outcome == ops.LEGACY_ABSENT
    assert gcloud.secrets == others


@pytest.mark.parametrize(
    ("stderr", "cause"),
    [
        pytest.param(
            GCP_PERMISSION_DENIED, "PERMISSION_DENIED", id="permission denied"
        ),
        pytest.param(
            "ERROR: (gcloud.secrets.delete) UNAVAILABLE: try later",
            "UNAVAILABLE",
            id="unavailable",
        ),
    ],
)
def test_gcp_a_real_failure_stops_with_its_cause_and_is_never_absent(
    tmp_path: Path, stderr: str, cause: str
) -> None:
    """A permission failure whose text holds `404` (the project id does) is no more an
    absent secret than any other failure is."""
    ops = _ops()
    root, name, project, prefix = _gcp_instance(tmp_path)
    legacy, others = _gcp_store(prefix)
    gcloud = FakeGcloud(
        project, {legacy, *others}, failing_with=stderr.format(name=legacy)
    )

    with pytest.raises(ops.LegacyRemovalError) as raised:
        ops.remove_legacy_entry(root, name, region=None, runner=gcloud)

    message = str(raised.value)
    assert cause in message, "the cause of the failure is in the message"
    assert name in message and legacy in message
    assert gcloud.secrets == {legacy, *others}


def test_gcp_a_machine_without_the_gcloud_cli_stops_naming_it(tmp_path: Path) -> None:
    ops = _ops()
    root, name, _, _ = _gcp_instance(tmp_path)

    with pytest.raises(ops.LegacyRemovalError, match="gcloud"):
        ops.remove_legacy_entry(root, name, region=None, runner=_RunnerWithoutTheCli())


def test_gcp_without_an_address_record_names_the_deploy_and_runs_nothing(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _GCP)

    with pytest.raises(ops.LegacyRemovalError, match="make instance-deploy"):
        ops.remove_legacy_entry(root, name, region=None, runner=_RunnerThatMustNotRun())


# ---------------------------------------------------------------------------
# Every kind: what is refused before any command runs
# ---------------------------------------------------------------------------


def test_an_ssh_engine_has_no_store_and_nothing_runs(tmp_path: Path) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _SSH)

    with pytest.raises(ops.LegacyRemovalError, match="ssh") as raised:
        ops.remove_legacy_entry(
            root, name, region=_region(), runner=_RunnerThatMustNotRun()
        )

    assert name in str(raised.value)


@pytest.mark.parametrize("name", ["", "../escape", "has space", "a/b"])
def test_a_malformed_instance_name_is_refused_before_any_command_runs(
    tmp_path: Path, name: str
) -> None:
    ops = _ops()
    root = tmp_path / "repo"
    root.mkdir()

    with pytest.raises(ops.LegacyRemovalError):
        ops.remove_legacy_entry(
            root, name, region=_region(), runner=_RunnerThatMustNotRun()
        )


def test_a_manifest_that_cannot_be_read_is_a_removal_error_not_a_traceback(
    tmp_path: Path,
) -> None:
    ops = _ops()
    root, name = _repository(tmp_path, _SSH)
    instances.engine_manifest_path(root, name).write_text("{not json", encoding="utf-8")

    with pytest.raises(ops.LegacyRemovalError):
        ops.remove_legacy_entry(
            root, name, region=_region(), runner=_RunnerThatMustNotRun()
        )


def test_the_manifest_helper_writes_what_the_ssh_cases_read(tmp_path: Path) -> None:
    """The ssh cases rely on `seed_instance` declaring a valid ssh engine."""
    root, name = _repository(tmp_path, _SSH)

    assert instances.read_kind(root, name) == _SSH
    assert json.loads(instances.engine_manifest_path(root, name).read_text("utf-8"))
