"""`push-secrets.sh` and the removal of the legacy store entry it runs after publishing.

Every case runs the real script under bash, end to end, against stand-ins: a `python3`
that answers the resolver and the address readers and records the removal command it is
asked to run, and one stub each of `aws`, `az`, `gcloud` and `docker`. All of them
append to one log, so the order of the calls is what the log says, and a CLI of a kind
that is not being operated could not run unseen, because every one of them is a stub.

What the cases pin: the removal command runs once, after the publish, for the one
kind that still has a store (gcp), with the instance; the line it prints reaches the
operator before the success line; a failure fails the run with the command's message
and the way to run it again; an ssh engine never runs it; and the EC2 and azure
kinds are refused, because their containers are seeded at build time and there is no
store to publish to. The arguments logged are replayed through the real argument
parser of `devcontainer_config.cli`, which binds the script to the command it calls.

The removal is an input of the script: `SECRETS_PUBLISH_ONLY` is 0 (unset is 0) to
remove, 1 to publish and leave the store's other entries alone, and any other value
stops the script. The publish a build or a rebuild makes is the second case: the cases
here run the real `rdc_ensure_secrets_current` of `container.sh` against the real
script and show that it passes 1 for a kind with a store, so a removal that would fail
cannot fail a build, and that a build of a seeded kind calls no store at all.
"""

from __future__ import annotations

import os
import shlex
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
_RD_DIR = _REPO_ROOT / ".devcontainer" / "remote-docker"
_PUSH_SECRETS_SH = _RD_DIR / "push-secrets.sh"
_CONTAINER_SH = _RD_DIR / "container.sh"

_TIMEOUT_ENV_VAR = "PUSH_SECRETS_LEGACY_REMOVAL_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_BASH_BIN = shutil.which("bash")
_REAL_PYTHON = shutil.which("python3")

_COMMAND = "instance-legacy-remove"
_FUNCTION = "rd_remove_legacy_store_entry"
_PUBLISH_ONLY = "SECRETS_PUBLISH_ONLY"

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
    "PROFILE",
    "RD_INSTANCE_RESOLVED",
    "REMOTE_AWS_PROFILE",
    "REMOTE_AWS_REGION",
    "REMOTE_DOCKER_CONTEXT",
    "REMOTE_INSTANCE_ID",
    _PUBLISH_ONLY,
)

# What the stand-in `python3` does with each command the script runs through it; every
# other command runs under the real interpreter, as the script would run it.
_STAND_IN_PYTHON = """#!/bin/sh
if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]; then
  command="$3"
  shift 3
  case "$command" in
    resolve-instance) cat "$FAKE_RESOLVE_BLOCK"; exit 0 ;;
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
[ "TOOL" != docker ] || [ "$1" != --context ] || shift 2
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


def _build_publish_script(tmp_path: Path) -> str:
    """The publish a build makes: the real `rdc_ensure_secrets_current` of
    `container.sh`, set up as the build sets it up (the instance resolved, the
    repository root named) and run once.

    The function is read out of `container.sh` and not copied, so what is run is what a
    build runs; it calls the real `push-secrets.sh` through `${RD_DIR}`.
    """
    body = _function_body(
        "rdc_ensure_secrets_current", text=_CONTAINER_SH.read_text(encoding="utf-8")
    )
    return (
        "set -euo pipefail\n"
        f'source "{_RD_DIR}/lib.sh"\n'
        "rd_load_config\n"
        "rd_resolve_instance\n"
        f"REPO_ROOT={shlex.quote(str(tmp_path))}\n"
        f"rdc_ensure_secrets_current() {{{body}}}\n"
        "rdc_ensure_secrets_current\n"
    )


def _run_push_secrets(
    tmp_path: Path,
    kind: str,
    *,
    removal_failure: str | None = None,
    publish_only: str | None = None,
    through_a_build: bool = False,
) -> _Run:
    """`push-secrets.sh` for one instance of `kind`, and the log of what it ran.

    `publish_only` is the value of `SECRETS_PUBLISH_ONLY` the run is given, when it is
    given one; `through_a_build` runs the script the way a build runs it, through
    `rdc_ensure_secrets_current`, which finds the store copy older and publishes.
    """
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
        FAKE_PROJECT=f"project-{uuid.uuid4().hex[:8]}",
        FAKE_PREFIX=f"prefix-{uuid.uuid4().hex[:8]}",
        FAKE_CONTAINER_ID=uuid.uuid4().hex,
        FAKE_REMOVAL_REPORT=report,
    )
    if removal_failure is not None:
        env["FAKE_REMOVAL_FAILURE"] = removal_failure
    if publish_only is not None:
        env[_PUBLISH_ONLY] = publish_only
    command = (
        [_BASH_BIN, "-c", _build_publish_script(tmp_path)]
        if through_a_build
        else [_BASH_BIN, str(_PUSH_SECRETS_SH)]
    )
    result = subprocess.run(
        command,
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


# The store CLI each kind still publishes with, and the publish call it makes. The
# EC2 and azure kinds have no entry: their publish is gone with their store, and
# both kinds are refused.
_PUBLISHES = {
    _GCP: ("gcloud", "gcloud secrets "),
}


@pytest.mark.parametrize("kind", sorted(_PUBLISHES))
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


@pytest.mark.parametrize("kind", sorted(_PUBLISHES))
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


def test_an_ec2_instance_is_refused_naming_the_seed_its_build_makes(
    tmp_path: Path,
) -> None:
    """The EC2 kind reaches no store arm: its container is seeded at build time, so
    there is nothing to publish and nothing to refresh here."""
    run = _run_push_secrets(tmp_path, _EC2)

    assert run.result.returncode != 0, run.result.stdout[-600:]
    assert "no store" in run.result.stderr, run.result.stderr
    assert "rebuild" in run.result.stderr, (
        "the refusal names the rebuild that reseeds the container"
    )
    assert run.calls == [], (
        "no store CLI ran: the refusal stops the run before anything is published "
        "or removed"
    )


def test_an_azure_instance_is_refused_naming_the_seed_its_build_makes(
    tmp_path: Path,
) -> None:
    """The azure kind reaches no store arm either: its container is seeded at
    build time like an EC2 one, so the same refusal stops the run before any
    vault is reached and before the legacy entry of a store the kind does not
    have could be looked for."""
    run = _run_push_secrets(tmp_path, _AZURE)

    assert run.result.returncode != 0, run.result.stdout[-600:]
    assert "no store" in run.result.stderr, run.result.stderr
    assert "rebuild" in run.result.stderr, (
        "the refusal names the rebuild that reseeds the container"
    )
    assert run.calls == [], (
        "no store CLI ran: the refusal stops the run before anything is published "
        "or removed"
    )


@pytest.mark.parametrize("kind", sorted(_PUBLISHES))
def test_the_removal_names_the_instance_alone(tmp_path: Path, kind: str) -> None:
    run = _run_push_secrets(tmp_path, kind)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    removal = _the_removal(run)
    assert removal == f"removal {run.instance} | AWS_PROFILE=unset", (
        "no region and no AWS profile: neither is any use to the kind"
    )


@pytest.mark.parametrize("kind", sorted(_PUBLISHES))
def test_what_the_script_passes_is_accepted_by_the_command_it_names(
    tmp_path: Path, kind: str
) -> None:
    """Replay the logged arguments through the parser of the real command."""
    run = _run_push_secrets(tmp_path, kind)
    removal = _the_removal(run)
    arguments = removal.removeprefix("removal ").partition(" | ")[0].split()

    parsed = import_cli()._build_parser().parse_args([_COMMAND, *arguments])

    assert parsed.name == run.instance
    assert parsed.region is None, "no region rides a store kind's removal"
    assert parsed.profile is None, "no profile rides a store kind's removal"


@pytest.mark.parametrize("kind", sorted(_PUBLISHES))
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
    assert any(call.startswith("docker ") and " exec " in call for call in run.calls), (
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


# ---------------------------------------------------------------------------
# The removal is an input: SECRETS_PUBLISH_ONLY, 0 or 1
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(_PUBLISHES))
def test_publish_only_publishes_and_leaves_the_removal_out(
    tmp_path: Path, kind: str
) -> None:
    """With a removal that would fail: it is not run, so the run succeeds."""
    cause = f"ERROR: cause-{uuid.uuid4().hex[:8]}"

    run = _run_push_secrets(tmp_path, kind, publish_only="1", removal_failure=cause)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    assert any(call.startswith(_PUBLISHES[kind][1]) for call in run.calls), (
        "the publish ran"
    )
    assert _removals(run) == [], "nothing was removed"
    assert "Secrets published" in run.result.stdout
    assert cause not in run.result.stderr


@pytest.mark.parametrize("kind", sorted(_PUBLISHES))
def test_zero_is_the_default_and_removes(tmp_path: Path, kind: str) -> None:
    (tmp_path / "unset").mkdir()
    (tmp_path / "zero").mkdir()
    unset = _run_push_secrets(tmp_path / "unset", kind)
    zero = _run_push_secrets(tmp_path / "zero", kind, publish_only="0")

    assert unset.result.returncode == zero.result.returncode == 0
    assert len(_removals(unset)) == len(_removals(zero)) == 1


@pytest.mark.parametrize("kind", [*_PUBLISHES, _SSH, _EC2])
def test_a_value_the_script_does_not_know_stops_it_before_anything_runs(
    tmp_path: Path, kind: str
) -> None:
    run = _run_push_secrets(tmp_path, kind, publish_only="banana")

    assert run.result.returncode != 0
    assert _PUBLISH_ONLY in run.result.stderr, "the message names the variable"
    assert "banana" in run.result.stderr, "and the value it was given"
    assert run.calls == [], "no publish and no removal ran"


@pytest.mark.parametrize("value", ["", "yes", "true", "2", "01", " 1", "1 ", "-1"])
def test_only_exactly_0_and_1_are_known(tmp_path: Path, value: str) -> None:
    run = _run_push_secrets(tmp_path, _GCP, publish_only=value)

    assert run.result.returncode != 0
    assert _PUBLISH_ONLY in run.result.stderr
    assert run.calls == []


def test_an_ssh_engine_accepts_publish_only_and_delivers(tmp_path: Path) -> None:
    run = _run_push_secrets(tmp_path, _SSH, publish_only="1")

    assert run.result.returncode == 0, run.result.stderr[-600:]
    assert "Configuration delivered" in run.result.stdout


# ---------------------------------------------------------------------------
# The publish of a build or a rebuild: publish only
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", sorted(_PUBLISHES))
def test_a_build_only_publishes_and_a_removal_that_would_fail_cannot_fail_it(
    tmp_path: Path, kind: str
) -> None:
    cause = f"ERROR: cause-{uuid.uuid4().hex[:8]}"

    run = _run_push_secrets(tmp_path, kind, through_a_build=True, removal_failure=cause)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    assert any(call.startswith(_PUBLISHES[kind][1]) for call in run.calls), (
        f"the build published: {run.calls}"
    )
    assert _removals(run) == [], "a build deletes nothing"
    assert cause not in run.result.stderr


@pytest.mark.parametrize("kind", [_EC2, _AZURE])
def test_a_build_of_a_seeded_kind_calls_no_store_at_all(
    tmp_path: Path, kind: str
) -> None:
    """The seeded kinds' freshness step returns before any store probe: the payload
    the build seeds is fresh by construction, so there is nothing to compare and
    nothing to publish."""
    run = _run_push_secrets(tmp_path, kind, through_a_build=True)

    assert run.result.returncode == 0, run.result.stderr[-600:]
    assert run.calls == [], f"no store call of any kind: {run.calls}"


def test_container_sh_passes_the_one_input_for_its_publish() -> None:
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    body = _function_body("rdc_ensure_secrets_current", text=text)

    assert f'{_PUBLISH_ONLY}=1 "${{RD_DIR}}/push-secrets.sh"' in body
    assert text.count(_PUBLISH_ONLY) == 1, "container.sh names the input once"
