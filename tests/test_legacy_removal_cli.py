"""The `instance-legacy-remove` command, the one `make push-secrets` runs.

Each case runs `devcontainer_config.cli.main` in a real git checkout, with the store CLI
of the instance's kind replaced by the stand-ins of `tests/legacy_store_support.py`, and
reads what the command prints and the exit code it returns. The removal itself is pinned
by `tests/test_legacy_removal.py`; what is pinned here is that the command reaches it,
prints the one line it reports, and turns a refusal or a failure into an exit code of 1
with the cause on stderr and no traceback.
"""

from __future__ import annotations

import importlib
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config import instances
from gitfixtures import generated_root, init_repo, run_cli
from legacy_store_support import (
    AWS_ACCESS_DENIED,
    FakeAws,
    FakeAz,
    FakeGcloud,
    clear_aws_account_variables,
    instance_name,
    point_docker_config_at,
    seed_instance,
    write_azure_record,
    write_gcp_record,
)

_COMMAND = "instance-legacy-remove"


@pytest.fixture(autouse=True)
def _docker_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    return point_docker_config_at(tmp_path, monkeypatch)


@pytest.fixture(autouse=True)
def _no_aws_account_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_aws_account_variables(monkeypatch)


def _legacy_name(kind: str, scope: str) -> str:
    entries = importlib.import_module("devcontainer_config.legacy").ENTRIES
    return str(entries[kind].name_under(scope))


def _store_of(kind: str) -> str:
    entries = importlib.import_module("devcontainer_config.legacy").ENTRIES
    return str(entries[kind].store)


def _checkout(tmp_path: Path, kind: str) -> tuple[Path, str]:
    """A git checkout holding one instance of `kind`."""
    root = generated_root(tmp_path)
    init_repo(root)
    name = instance_name()
    seed_instance(root, name, kind)
    return root, name


def _ec2(root: Path, name: str) -> tuple[Any, str, list[str]]:
    legacy = _legacy_name(instances.ENGINE_KIND_EC2, instances.parameter_prefix(name))
    region = f"test-{uuid.uuid4().hex[:6]}-1"
    profile = f"profile-{uuid.uuid4().hex[:8]}"
    return (
        FakeAws({legacy}, profile=profile),
        legacy,
        ["--region", region, "--profile", profile],
    )


def _azure(root: Path, name: str) -> tuple[Any, str, list[str]]:
    vault = f"kv-{uuid.uuid4().hex[:10]}"
    write_azure_record(root, name, vault)
    legacy = _legacy_name(instances.ENGINE_KIND_AZURE, vault)
    return FakeAz(vault, {legacy}), legacy, []


def _gcp(root: Path, name: str) -> tuple[Any, str, list[str]]:
    project = f"proj-{uuid.uuid4().hex[:8]}"
    prefix = f"gd-{uuid.uuid4().hex[:8]}"
    write_gcp_record(root, name, project=project, prefix=prefix)
    legacy = _legacy_name(instances.ENGINE_KIND_GCP, prefix)
    return FakeGcloud(project, {legacy}), legacy, []


_KINDS = [
    pytest.param(instances.ENGINE_KIND_EC2, _ec2, id="ec2"),
    pytest.param(instances.ENGINE_KIND_AZURE, _azure, id="azure"),
    pytest.param(instances.ENGINE_KIND_GCP, _gcp, id="gcp"),
]


def _run(monkeypatch: pytest.MonkeyPatch, root: Path, runner: Any, *args: str) -> int:
    ops = importlib.import_module("devcontainer_config.instance_ops")
    monkeypatch.setattr(ops, "subprocess_runner", runner)
    return run_cli(monkeypatch, root, [_COMMAND, *args])


@pytest.mark.parametrize(("kind", "seed"), _KINDS)
def test_the_command_prints_removed_then_absent_and_exits_zero_each_time(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    seed: Callable[[Path, str], tuple[Any, str, list[str]]],
) -> None:
    root, name = _checkout(tmp_path, kind)
    runner, legacy, options = seed(root, name)

    first = _run(monkeypatch, root, runner, name, *options)
    first_out = capsys.readouterr().out
    second = _run(monkeypatch, root, runner, name, *options)
    second_out = capsys.readouterr().out

    assert first == second == 0
    first_lines = first_out.splitlines()
    second_lines = second_out.splitlines()
    assert len(first_lines) == len(second_lines) == 1, "one line per run"
    assert first_lines[0].startswith(f"{kind}: {_store_of(kind)} entry {legacy}: ")
    assert first_lines[0].split(": ")[-1].split(" (")[0] == "removed"
    assert second_lines[0] == f"{kind}: {_store_of(kind)} entry {legacy}: absent"


def test_a_store_failure_exits_one_with_the_cause_and_no_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, name = _checkout(tmp_path, instances.ENGINE_KIND_EC2)
    _, _, options = _ec2(root, name)
    runner = FakeAws(set(), failing_with=AWS_ACCESS_DENIED)

    code = _run(monkeypatch, root, runner, name, *options)

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "ERROR" in captured.err
    assert "AccessDeniedException" in captured.err
    assert "Traceback" not in captured.err


def test_an_ec2_instance_needs_the_region_and_nothing_runs_without_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, name = _checkout(tmp_path, instances.ENGINE_KIND_EC2)
    runner, _, _ = _ec2(root, name)

    code = _run(monkeypatch, root, runner, name)

    captured = capsys.readouterr()
    assert code == 1
    assert "--region" in captured.err
    assert "Traceback" not in captured.err
    assert runner.calls == []


def test_an_ec2_instance_needs_the_profile_and_nothing_runs_without_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, name = _checkout(tmp_path, instances.ENGINE_KIND_EC2)
    runner, _, options = _ec2(root, name)

    code = _run(monkeypatch, root, runner, name, *options[:2])

    captured = capsys.readouterr()
    assert code == 1
    assert "--profile" in captured.err
    assert "Traceback" not in captured.err
    assert runner.calls == []


def test_the_command_deletes_as_the_profile_it_is_given_and_not_exported_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, name = _checkout(tmp_path, instances.ENGINE_KIND_EC2)
    runner, legacy, options = _ec2(root, name)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", f"AKIA{uuid.uuid4().hex[:12].upper()}")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", uuid.uuid4().hex)

    code = _run(monkeypatch, root, runner, name, *options)

    out = capsys.readouterr().out
    assert code == 0
    kind = instances.ENGINE_KIND_EC2
    assert out.strip() == f"{kind}: {_store_of(kind)} entry {legacy}: removed"
    assert runner.profiles == [options[options.index("--profile") + 1]]


def test_an_ssh_engine_is_refused_and_nothing_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root, name = _checkout(tmp_path, instances.ENGINE_KIND_SSH)
    runner = FakeAws(set())

    code = _run(monkeypatch, root, runner, name, "--region", "test-1")

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert name in captured.err
    assert runner.calls == []
