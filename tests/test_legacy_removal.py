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
    AWS_THROTTLED,
    FakeAws,
    instance_name,
    seed_instance,
)

_EC2 = instances.ENGINE_KIND_EC2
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
    """Keep the instance's address record, which lives under DOCKER_CONFIG, in tmp_path.

    `certs` is imported first: its module-level default certificate root freezes the
    value at first import, and it must not freeze this one.
    """
    importlib.import_module("devcontainer_config.certs")
    docker_config = tmp_path / "docker-config"
    docker_config.mkdir()
    monkeypatch.setenv("DOCKER_CONFIG", str(docker_config))
    return docker_config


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
