"""`push-secrets.sh` delivers into SSH containers and refuses every store kind.

Every case runs the real script under bash, end to end, against stand-ins: a `python3`
that answers the resolver and records nothing else, and one stub each of `aws`, `az`,
`gcloud` and `docker`. All of them append to one log, so the order of the calls is
what the log says, and a CLI of a kind that is not being operated could not run
unseen, because every one of them is a stub.

What the cases pin: an ssh engine is given the delivery over the running container;
the EC2, azure and gcp kinds are refused, because their containers are seeded at
build time and there is no store to publish to and no entry to remove from. The
store-side removal that earlier releases' publishes ran is gone with the last store
kind; the legacy entry of an existing instance stays reachable through
`instance-legacy-remove`, whose registry is #84's work and carries no shell.env term.

The old publish input, which gated the store publish of a build, is gone with
that publish: no build or rebuild runs this script, so there is nothing to
publish and nothing to gate, and a build of any kind reaches no store at all.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path
from typing import NamedTuple

import pytest
from devcontainer_config import instances
from devcontainer_config.hostprobe import read_positive_seconds
from legacy_store_support import instance_name
from superseded_terms import hits_in

_REPO_ROOT = Path(__file__).resolve().parent.parent
_RD_DIR = _REPO_ROOT / ".devcontainer" / "remote-docker"
_PUSH_SECRETS_SH = _RD_DIR / "push-secrets.sh"
_CONTAINER_SH = _RD_DIR / "container.sh"

_TIMEOUT_ENV_VAR = "PUSH_SECRETS_LEGACY_REMOVAL_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_BASH_BIN = shutil.which("bash")
_REAL_PYTHON = shutil.which("python3")

_EC2 = instances.ENGINE_KIND_EC2
_AZURE = instances.ENGINE_KIND_AZURE
_GCP = instances.ENGINE_KIND_GCP
_SSH = instances.ENGINE_KIND_SSH

# The kinds whose container is seeded at build time: one refusal serves all three.
_SEEDED = (_EC2, _AZURE, _GCP)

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
    "PROFILE",
    "RD_INSTANCE_RESOLVED",
    "REMOTE_AWS_PROFILE",
    "REMOTE_AWS_REGION",
    "REMOTE_DOCKER_CONTEXT",
    "REMOTE_INSTANCE_ID",
)

# What the stand-in `python3` does with the resolve command the script runs through
# it; every other command runs under the real interpreter, as the script would run it.
_STAND_IN_PYTHON = """#!/bin/sh
if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]; then
  command="$3"
  shift 3
  if [ "$command" = "resolve-instance" ]; then
    cat "$FAKE_RESOLVE_BLOCK"
    exit 0
  fi
  set -- -m devcontainer_config.cli "$command" "$@"
fi
exec "$REAL_PYTHON" "$@"
"""

# A CLI stub that records its argv and succeeds at everything.
_RECORDING_STUB = """#!/bin/sh
printf 'TOOL %s\\n' "$*" >> "$FAKE_LOG"
[ "TOOL" != docker ] || [ "$1" != --context ] || shift 2
[ "TOOL" = docker ] && [ "$1" = ps ] && printf '%s\\n' "$FAKE_CONTAINER_ID"
exit 0
"""


class _Run(NamedTuple):
    result: subprocess.CompletedProcess[str]
    calls: list[str]
    instance: str


def _timeout() -> float:
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def _resolve_block(tmp_path: Path, kind: str, instance: str) -> str:
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir(exist_ok=True)
    (certs_dir / "instance-id").write_text(f"i-{uuid.uuid4().hex[:17]}\n", "utf-8")
    context = f"context-{uuid.uuid4().hex[:8]}"
    common = f"INSTANCE={instance}\nDOCKER_CONTEXT={context}\nCERTS_DIR={certs_dir}\n"
    if kind == _EC2:
        return common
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


def _run_push_secrets(tmp_path: Path, kind: str) -> _Run:
    """`push-secrets.sh` for one instance of `kind`, and the log of what it ran."""
    assert _BASH_BIN is not None and _REAL_PYTHON is not None
    instance = instance_name()
    region = f"test-{uuid.uuid4().hex[:6]}-1"
    profile = f"profile-{uuid.uuid4().hex[:8]}"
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
        FAKE_CONTAINER_ID=uuid.uuid4().hex,
    )
    result = subprocess.run(
        [_BASH_BIN, str(_PUSH_SECRETS_SH)],
        capture_output=True,
        text=True,
        timeout=_timeout(),
        env=env,
    )
    calls = log.read_text(encoding="utf-8").splitlines()
    return _Run(result, calls, instance)


@pytest.mark.parametrize("kind", _SEEDED, ids=lambda kind: f"kind={kind}")
def test_a_seeded_instance_is_refused_naming_the_seed_its_build_makes(
    tmp_path: Path, kind: str
) -> None:
    """The kind reaches no store arm: its container is seeded at build time, so
    there is nothing to publish and nothing to refresh here."""
    run = _run_push_secrets(tmp_path, kind)

    assert run.result.returncode != 0, run.result.stdout[-600:]
    assert "no store" in run.result.stderr, run.result.stderr
    assert "rebuild" in run.result.stderr, (
        "the refusal names the rebuild that reseeds the container"
    )
    assert run.calls == [], (
        "no store CLI ran: the refusal stops the run before anything is "
        f"published or removed ({run.calls})"
    )


def test_an_ssh_engine_is_given_the_delivery_and_nothing_else(tmp_path: Path) -> None:
    run = _run_push_secrets(tmp_path, _SSH)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    assert "Configuration delivered" in run.result.stdout
    assert any(call.startswith("docker ") and " exec " in call for call in run.calls), (
        "the delivery ran, so the absence below is not an early exit"
    )
    assert {call.split()[0] for call in run.calls} == {"docker"}, (
        f"an ssh engine runs docker alone: {run.calls}"
    )


def test_the_script_carries_no_store_surface_and_no_publish_input() -> None:
    text = _PUSH_SECRETS_SH.read_text(encoding="utf-8")
    assert hits_in(text) == [], (
        "push-secrets.sh names no interface the profile build superseded: the "
        "store publishes, the removal that followed one and the input that "
        "gated it are on that list (the list is "
        "tests/data/superseded-references.txt)"
    )
    assert "instance-legacy-remove" not in text, (
        "the store-side removal ran after a store publish, and no store "
        "publish remains for it to follow"
    )
    assert "shell-env" not in text, "no store entry of any spelling is named"


def test_a_build_of_any_kind_reaches_no_publish() -> None:
    """A build seeds its own payload, so container.sh reaches this script for no
    kind at all: the script's one caller was the store check the last store
    kind retired."""
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    assert "push-secrets.sh" not in text, (
        "the build runs no delivery: the payload it seeds is the container's "
        "copy, and no store publish exists to refresh"
    )


def test_a_kind_no_arm_names_is_refused_at_the_tail(tmp_path: Path) -> None:
    """A resolved kind that is neither ssh nor a seeded kind is refused, never
    fallen off in silence: the delivery and the refusal name every kind there
    is, so the tail stops a hand-set value that stands in for a resolution."""
    run = _run_push_secrets(tmp_path, "weird")

    assert run.result.returncode != 0, run.result.stdout[-600:]
    assert "no channel" in run.result.stderr, run.result.stderr
    assert run.calls == [], f"a kind no arm names runs nothing: {run.calls}"
