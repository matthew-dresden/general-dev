"""`push-secrets.sh` and the removal of the legacy store entry it runs after publishing.

Every case runs the real script under bash, end to end, against stand-ins: a `python3`
that answers the resolver and the address readers and records the removal command it is
asked to run, and one stub each of `aws`, `az`, `gcloud` and `docker`. All of them
append to one log, so the order of the calls is what the log says, and a CLI of a kind
that is not being operated could not run unseen, because every one of them is a stub.

What the cases pin: the removal command runs once, after the publish, for each of the
three kinds that have a store, with the instance and (for EC2 alone) the region and the
AWS profile the publish uses; the line it prints reaches the operator before the
success line; a failure fails the run with the command's message and the way to run it
again; and an ssh engine never runs it. The arguments logged are replayed through the
real argument parser of `devcontainer_config.cli`, which binds the script to the
command it calls.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import _function_body
from devcontainer_config import instances
from devcontainer_config.hostprobe import read_positive_seconds
from gitfixtures import import_cli
from legacy_store_support import instance_name

_REPO_ROOT = Path(__file__).resolve().parent.parent
_PUSH_SECRETS_SH = _REPO_ROOT / ".devcontainer" / "remote-docker" / "push-secrets.sh"

_TIMEOUT_ENV_VAR = "PUSH_SECRETS_LEGACY_REMOVAL_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_BASH_BIN = shutil.which("bash")
_REAL_PYTHON = shutil.which("python3")

_COMMAND = "instance-legacy-remove"
_FUNCTION = "rd_remove_legacy_store_entry"

_EC2 = instances.ENGINE_KIND_EC2
_AZURE = instances.ENGINE_KIND_AZURE
_GCP = instances.ENGINE_KIND_GCP
_SSH = instances.ENGINE_KIND_SSH

# The shell variables the run must resolve or default on its own, so that nothing this
# machine exports can stand in for what the stand-in resolver says.
_RUN_UNSET = (
    "AWS_PROFILE",
    "CONTAINER_USER",
    "CONTAINER_WORKSPACES_ROOT",
    "ENGINE",
    "ENGINE_DOCKER_ADDR",
    "ENGINE_ENDPOINT",
    "ENGINE_HOST",
    "ENGINE_PORT",
    "ENGINE_USER",
    "INSTANCE",
    "KIND",
    "PARAMETER_PREFIX",
    "PROFILE",
    "RD_INSTANCE_RESOLVED",
    "REMOTE_AWS_PROFILE",
    "REMOTE_AWS_REGION",
    "REMOTE_DOCKER_CONTEXT",
    "REMOTE_INSTANCE_ID",
)

# What the stand-in `python3` does with each command the script runs through it; every
# other command runs under the real interpreter, as the script would run it.
_STAND_IN_PYTHON = """#!/bin/sh
if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]; then
  command="$3"
  shift 3
  case "$command" in
    resolve-instance) cat "$FAKE_RESOLVE_BLOCK"; exit 0 ;;
    secrets-vault) printf '%s\\n' "$FAKE_VAULT"; exit 0 ;;
    gcp-secrets-prefix) printf '%s\\n' "$FAKE_PREFIX"; exit 0 ;;
    gcp-project-id) printf '%s\\n' "$FAKE_PROJECT"; exit 0 ;;
    COMMAND)
      printf 'removal %s | AWS_PROFILE=%s\\n' "$*" "${AWS_PROFILE-unset}" >> "$FAKE_LOG"
      if [ -n "${FAKE_REMOVAL_FAILURE:-}" ]; then
        printf '%s\\n' "$FAKE_REMOVAL_FAILURE" >&2
        exit 1
      fi
      printf '%s\\n' "$FAKE_REMOVAL_REPORT"
      exit 0 ;;
  esac
  set -- -m devcontainer_config.cli "$command" "$@"
fi
exec "$REAL_PYTHON" "$@"
""".replace("COMMAND", _COMMAND)

# A CLI stub that records its argv and succeeds at everything.
_RECORDING_STUB = """#!/bin/sh
printf 'TOOL %s\\n' "$*" >> "$FAKE_LOG"
[ "TOOL" = docker ] && [ "$1" = ps ] && printf '%s\\n' "$FAKE_CONTAINER_ID"
exit 0
"""


class _Run(NamedTuple):
    result: subprocess.CompletedProcess[str]
    calls: list[str]
    instance: str
    region: str
    profile: str
    report: str


def _timeout() -> float:
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def _resolve_block(tmp_path: Path, kind: str, instance: str) -> str:
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir(exist_ok=True)
    (certs_dir / "instance-id").write_text(f"i-{uuid.uuid4().hex[:17]}\n", "utf-8")
    context = f"context-{uuid.uuid4().hex[:8]}"
    common = f"INSTANCE={instance}\nDOCKER_CONTEXT={context}\nCERTS_DIR={certs_dir}\n"
    if kind == _EC2:
        return common + f"PARAMETER_PREFIX=/devcontainer/{instance}\n"
    if kind == _SSH:
        host = f"engine-{uuid.uuid4().hex[:8]}.example.invalid"
        return common + (
            f"KIND={kind}\n"
            f"ENGINE_HOST={host}\n"
            "ENGINE_PORT=22\n"
            "ENGINE_USER=dev\n"
            "ENGINE_DOCKER_ADDR=/var/run/docker.sock\n"
            f"ENGINE_ENDPOINT=ssh://dev@{host}:22\n"
        )
    return common + f"KIND={kind}\n"


def _install_stubs(bin_dir: Path) -> None:
    bin_dir.mkdir(exist_ok=True)
    python = bin_dir / "python3"
    python.write_text(_STAND_IN_PYTHON, encoding="utf-8")
    python.chmod(0o755)
    for tool in ("aws", "az", "gcloud", "docker"):
        stub = bin_dir / tool
        stub.write_text(_RECORDING_STUB.replace("TOOL", tool), encoding="utf-8")
        stub.chmod(0o755)


def _run_push_secrets(
    tmp_path: Path, kind: str, *, removal_failure: str | None = None
) -> _Run:
    """`push-secrets.sh` for one instance of `kind`, and the log of what it ran."""
    assert _BASH_BIN is not None and _REAL_PYTHON is not None
    instance = instance_name()
    region = f"test-{uuid.uuid4().hex[:6]}-1"
    profile = f"profile-{uuid.uuid4().hex[:8]}"
    report = f"{kind}: report-{uuid.uuid4().hex[:8]}"
    (tmp_path / "shell.env").write_text(
        f"export REMOTE_AWS_REGION='{region}'\n", encoding="utf-8"
    )
    block = tmp_path / "resolve-block.txt"
    block.write_text(_resolve_block(tmp_path, kind, instance), encoding="utf-8")
    log = tmp_path / "calls.log"
    log.write_text("", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    _install_stubs(bin_dir)

    env = {name: value for name, value in os.environ.items() if name not in _RUN_UNSET}
    env.update(
        PATH=f"{bin_dir}:{env.get('PATH', '')}",
        REAL_PYTHON=_REAL_PYTHON,
        SHELL_ENV_SOURCE=str(tmp_path / "shell.env"),
        REPO_SHELL_ENV=str(tmp_path / "shell.env"),
        CONTAINER_WORKSPACES_ROOT="/workspaces",
        REMOTE_AWS_REGION=region,
        REMOTE_AWS_PROFILE=profile,
        FAKE_LOG=str(log),
        FAKE_RESOLVE_BLOCK=str(block),
        FAKE_VAULT=f"vault-{uuid.uuid4().hex[:8]}",
        FAKE_PROJECT=f"project-{uuid.uuid4().hex[:8]}",
        FAKE_PREFIX=f"prefix-{uuid.uuid4().hex[:8]}",
        FAKE_CONTAINER_ID=uuid.uuid4().hex,
        FAKE_REMOVAL_REPORT=report,
    )
    if removal_failure is not None:
        env["FAKE_REMOVAL_FAILURE"] = removal_failure
    result = subprocess.run(
        [_BASH_BIN, str(_PUSH_SECRETS_SH)],
        capture_output=True,
        text=True,
        timeout=_timeout(),
        env=env,
    )
    calls = log.read_text(encoding="utf-8").splitlines()
    return _Run(result, calls, instance, region, profile, report)


def _removals(run: _Run) -> list[str]:
    return [call for call in run.calls if call.startswith("removal ")]


def _the_removal(run: _Run) -> str:
    removals = _removals(run)
    assert len(removals) == 1, f"one removal expected: {run.calls}"
    return removals[0]


# The store CLI each kind publishes with, and the publish call it makes.
_PUBLISHES = {
    _EC2: ("aws", "aws ssm put-parameter"),
    _AZURE: ("az", "az keyvault secret set"),
    _GCP: ("gcloud", "gcloud secrets "),
}


@pytest.mark.parametrize("kind", [_EC2, _AZURE, _GCP])
def test_the_removal_runs_once_after_the_publish_and_before_the_success_line(
    tmp_path: Path, kind: str
) -> None:
    run = _run_push_secrets(tmp_path, kind)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    removals = _removals(run)
    assert len(removals) == 1, f"one removal for one publish: {run.calls}"
    publishes = [
        index
        for index, call in enumerate(run.calls)
        if call.startswith(_PUBLISHES[kind][1])
    ]
    assert publishes, f"the publish did not run: {run.calls}"
    assert max(publishes) < run.calls.index(removals[0]), (
        "the removal runs after the publish"
    )
    assert run.calls[-1] == removals[0], "nothing runs after the removal"
    out = run.result.stdout
    assert run.report in out, "the line the command prints reaches the operator"
    assert out.index(run.report) < out.index("Secrets published"), (
        "the success line comes after the removal's line"
    )


@pytest.mark.parametrize("kind", [_EC2, _AZURE, _GCP])
def test_only_the_cli_of_the_kind_being_published_runs(
    tmp_path: Path, kind: str
) -> None:
    run = _run_push_secrets(tmp_path, kind)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    tools = {call.split()[0] for call in run.calls if not call.startswith("removal ")}
    assert tools == {_PUBLISHES[kind][0]}, (
        f"a {kind} instance runs {_PUBLISHES[kind][0]} and no other store CLI: "
        f"{run.calls}"
    )


def test_an_ec2_removal_carries_the_region_and_the_profile_the_publish_uses(
    tmp_path: Path,
) -> None:
    run = _run_push_secrets(tmp_path, _EC2)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    removal = _the_removal(run)
    arguments, _, environment = removal.removeprefix("removal ").partition(" | ")
    assert arguments == f"{run.instance} --region {run.region}"
    assert environment == f"AWS_PROFILE={run.profile}"
    publish = next(call for call in run.calls if call.startswith(_PUBLISHES[_EC2][1]))
    assert f"--profile {run.profile} --region {run.region}" in publish, (
        "the removal and the publish address the same profile and region"
    )


@pytest.mark.parametrize("kind", [_AZURE, _GCP])
def test_an_azure_or_gcp_removal_names_the_instance_alone(
    tmp_path: Path, kind: str
) -> None:
    run = _run_push_secrets(tmp_path, kind)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    removal = _the_removal(run)
    assert removal == f"removal {run.instance} | AWS_PROFILE=unset", (
        "no region and no AWS profile: neither is any use to the kind"
    )


@pytest.mark.parametrize("kind", [_EC2, _AZURE, _GCP])
def test_what_the_script_passes_is_accepted_by_the_command_it_names(
    tmp_path: Path, kind: str
) -> None:
    """Replay the logged arguments through the parser of the real command."""
    run = _run_push_secrets(tmp_path, kind)
    removal = _the_removal(run)
    arguments = removal.removeprefix("removal ").partition(" | ")[0].split()

    parsed = import_cli()._build_parser().parse_args([_COMMAND, *arguments])

    assert parsed.name == run.instance
    assert parsed.region == (run.region if kind == _EC2 else None)


@pytest.mark.parametrize("kind", [_EC2, _AZURE, _GCP])
def test_a_failed_removal_fails_the_run_with_its_message_and_the_way_to_run_it_again(
    tmp_path: Path, kind: str
) -> None:
    cause = f"ERROR: cause-{uuid.uuid4().hex[:8]}"

    run = _run_push_secrets(tmp_path, kind, removal_failure=cause)

    assert run.result.returncode != 0
    assert cause in run.result.stderr, "the command's own message is shown"
    assert f"make push-secrets INSTANCE={run.instance}" in run.result.stderr
    assert "Secrets published" not in run.result.stdout, (
        "a run that did not finish does not say it did"
    )
    assert len(_removals(run)) == 1
    assert any(call.startswith(_PUBLISHES[kind][1]) for call in run.calls), (
        "the publish ran before the removal failed"
    )


def test_an_ssh_engine_never_runs_the_removal(tmp_path: Path) -> None:
    run = _run_push_secrets(tmp_path, _SSH)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    assert "Configuration delivered" in run.result.stdout
    assert any(call.startswith("docker exec") for call in run.calls), (
        "the delivery ran, so the absence below is not an early exit"
    )
    assert _removals(run) == []
    assert {call.split()[0] for call in run.calls} == {"docker"}


def test_the_removal_is_defined_below_the_ssh_branch_and_only_there() -> None:
    text = _PUSH_SECRETS_SH.read_text(encoding="utf-8")
    ssh_at = text.index('if [ "${KIND:-}" = "ssh" ]')
    ssh_end = text.index("\nfi\n", ssh_at)

    body = _function_body(_FUNCTION, text=text)

    assert text.index(f"{_FUNCTION}()") > ssh_end, "the function sits below the branch"
    assert _FUNCTION not in text[:ssh_end], "the ssh branch cannot reach it"
    assert _COMMAND not in text[:ssh_end]
    assert f"cli {_COMMAND}" in body, "the one command removes the entry"
    assert text.count(_COMMAND) == 1, "one place runs the command"
