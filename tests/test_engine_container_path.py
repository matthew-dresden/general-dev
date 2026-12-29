"""The container path is engine-kind aware: an SSH engine runs with zero AWS.

P1 gave every instance an engine kind (`remote-instances/<name>/engine.json`;
the resolver prints `KIND=ssh` plus `ENGINE_*` values for an ssh engine and
no `KIND` line for EC2) and P2 made the forward kind-aware. P3 is the
container half, and the design it pins: for `KIND=ssh` engines, configuration
reaches the container through the SEED VOLUME, never Parameter Store --
postcreate-wrapper's existing file-present branch is the consumer, so the
whole container path needs no AWS credential anywhere.

lib.sh (behavioral, with a stand-in resolver, the pattern
`tests/test_engine_targeting.py` established): `rd_require_remote_config`
passes for a resolved ssh engine without any id or AWS value and still
demands `REMOTE_DOCKER_CONTEXT`, while the EC2 requirements keep their exact
shape; `rd_check_prereqs` drops the aws/session-manager-plugin pair for ssh;
`rd_engine_diagnosis` names the ssh forward and its refresh remedy, never an
aws sso login and never the SSM session.

container.sh (static, the approach of `tests/test_container_fleet.py` and
`tests/test_container_verify.py`: no docker in this file): the store
freshness probe runs for the one kind that still holds a store copy of
shell.env (gcp) and returns before any store probe for the three kinds
whose container is seeded at build time (ssh, ec2 and azure); the volume
seed writes the transformed shell.env over the seed container's stdin with
a chown for all three of those kinds, and carries no branch keyed on ec2
or azure anywhere in the build path, so an EC2 build and an azure build
run the seed call an SSH build runs; the up-path refresh drives the
forwards CLI in both branches -- the ssh flag form for ssh, the
instance-id form for ssm -- with no aws sso login text in the ssh branch
and no foreground `transport connect` anywhere; and the dispatch prelude
assigns only the gcp trio its container's postCreate bootstrap reads, with
no Parameter Store prefix and no vault name anywhere in the script.

config-payload.sh (behavioral): `write_shell_env_payload` applies the exact
transform push-secrets.sh has always published -- HOST_PROXY forced off,
BASH_ENV repointed, proxy/asdf/localscripts lines and comments and blanks
stripped -- and writes that one file and nothing else, which is what
container.sh's ssh seed and every store's publish render; push-secrets.sh
consumes that one transform instead of carrying its own copy. With no
caller-provided source it renders from the repository's own shell.env,
byte-identical to the render an explicit pin produces, and an explicit pin
still wins over the default -- the properties that keep container.sh's ssh
seed safe without any caller setup.

push-secrets.sh (static): the ssh branch resolves first, delivers over
stdin (`cat >`), verifies the file landed, and never touches Parameter
Store; the script carries no Parameter Store prefix anywhere, because the
EC2 kind is refused before any store arm could read one (its container is
seeded at build time, so there is no store to publish to); the workspace
path comes from the shared derivation, not a re-derived
`/devcontainer/<project>`; the CONTAINER_USER default lives here, next to
the execs that dereference it, not only in container.sh.

push-secrets.sh (behavioral, the ssh delivery run for real): with a
stand-in resolver exporting KIND=ssh, a docker stub that records every argv
and captures `exec -i`'s stdin while refusing nothing, and real fixture
sources, the run exits 0 with the payload file delivered into the running
container -- the rendered transform, as the defaulted or caller-pinned
CONTAINER_USER. Which containers receive it is
decided by labels alone, and is pinned in tests/test_push_secrets_selection.py.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from conftest import _function_body, _synthetic_instance_id
from devcontainer_config import repo
from devcontainer_config.hostprobe import read_positive_seconds
from superseded_terms import hits_in

_REPO_ROOT = Path(__file__).resolve().parent.parent
_RD_DIR = _REPO_ROOT / ".devcontainer" / "remote-docker"
_LIB_SH = _RD_DIR / "lib.sh"
_CONTAINER_SH = _RD_DIR / "container.sh"
_PUSH_SECRETS_SH = _RD_DIR / "push-secrets.sh"
_CONFIG_PAYLOAD_SH = _RD_DIR / "config-payload.sh"

_TIMEOUT_ENV_VAR = "ENGINE_CONTAINER_PATH_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

# The block's context is deliberately NOT the context a caller pinned, the
# same way `tests/test_engine_targeting.py`'s stand-in names one: assertions
# here must be able to tell the two apart.
_RESOLVER_CONTEXT = "resolver-context-must-not-win"

_BASH_BIN = shutil.which("bash")


def _lib_text() -> str:
    return _LIB_SH.read_text(encoding="utf-8")


def _container_text() -> str:
    return _CONTAINER_SH.read_text(encoding="utf-8")


def _push_secrets_text() -> str:
    return _PUSH_SECRETS_SH.read_text(encoding="utf-8")


def _sh_function_body(name: str, text: str) -> str:
    return _function_body(name, text=text)


# ---------------------------------------------------------------------------
# The stand-in resolver. Mirrors `tests/test_engine_targeting.py`'s fake
# python3 -- a PATH-earlier interpreter that answers resolve-instance from a
# heredoc and forwards everything else to the real one -- because the shared
# helpers there are module-local and shaped for the EC2 block. The ssh block
# here is `_print_address_block`'s ssh shape, the one lib.sh's export loop
# consumes; the certificate directory is real so the id-store read runs.
# Nothing reaches docker, AWS or the network.
# ---------------------------------------------------------------------------


def _resolver_block(tmp_path: Path, *, kind: str) -> str:
    """The resolved address block a stand-in resolver prints, per kind.

    The block's shape is `_print_address_block`'s, and the certificate
    directory carries a real id store so the resolver's read of it runs --
    except for azure, which has no EC2 id behind it, so its block must
    answer with an empty certificate directory.
    """
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir(exist_ok=True)
    if kind != "azure":
        (certs_dir / "instance-id").write_text(
            _synthetic_instance_id(17) + "\n", encoding="utf-8"
        )
    if kind == "ssh":
        host = _engine_host()
        user = _engine_user()
        port = _engine_port()
        return (
            "INSTANCE=fake-inst\n"
            "KIND=ssh\n"
            f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n"
            f"CERTS_DIR={certs_dir}\n"
            f"ENGINE_HOST={host}\n"
            f"ENGINE_PORT={port}\n"
            f"ENGINE_USER={user}\n"
            f"ENGINE_DOCKER_ADDR=/var/run/docker-{uuid.uuid4().hex[:8]}.sock\n"
            f"ENGINE_ENDPOINT=ssh://{user}@{host}:{port}\n"
        )
    if kind == "azure":
        return (
            "INSTANCE=fake-inst\n"
            "KIND=azure\n"
            f"TERRAGRUNT_DIR={tmp_path / 'tg'}\n"
            f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n"
            f"CERTS_DIR={certs_dir}\n"
        )
    return (
        "INSTANCE=fake-inst\n"
        f"TERRAGRUNT_DIR={tmp_path / 'tg'}\n"
        "STATE_KEY=fake/inst\n"
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n"
        f"CERTS_DIR={certs_dir}\n"
    )


def _engine_host() -> str:
    return f"engine-{uuid.uuid4().hex[:8]}.example.invalid"


def _engine_user() -> str:
    return f"dev-{uuid.uuid4().hex[:8]}"


def _engine_port() -> int:
    return 20000 + int(uuid.uuid4().hex[:4], 16) % 10000


def _fake_resolver_bin(tmp_path: Path, block: str) -> str:
    """A PATH directory whose python3 answers resolve-instance with `block`."""
    real_python = shutil.which("python3")
    assert real_python is not None, "python3 must be installed to run this suite"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "python3"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]'
        ' && [ "$3" = "resolve-instance" ]; then\n'
        "  cat <<'RD_TEST_BLOCK'\n"
        f"{block}"
        "RD_TEST_BLOCK\n"
        "  exit 0\n"
        "fi\n"
        f'exec "{real_python}" "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(bin_dir)


def _lib_snippet_script(snippet: str) -> str:
    """A bash script that has sourced lib.sh from a clean variable slate."""
    return (
        "set -euo pipefail\n"
        "unset ENGINE INSTANCE DOCKER_CONTEXT REMOTE_DOCKER_CONTEXT"
        " REMOTE_INSTANCE_ID RD_INSTANCE_RESOLVED RD_INSTANCE_CALLER"
        " KIND ENGINE_HOST ENGINE_PORT ENGINE_USER ENGINE_DOCKER_ADDR"
        " ENGINE_ENDPOINT REMOTE_AWS_REGION REMOTE_AWS_PROFILE\n"
        f'source "{_LIB_SH}"\n'
        f"{snippet}"
    )


def _run_snippet(
    snippet: str, *, path_prepend: str | None = None, path_only: str | None = None
) -> subprocess.CompletedProcess[str]:
    """The snippet under a controlled PATH.

    `path_prepend` puts a directory first while keeping the machine's tools
    reachable (the stand-in resolver needs the real python3); `path_only`
    makes its directory the WHOLE PATH, so a tool missing from it is
    genuinely absent -- the property the prereqs and diagnosis tests
    observe. The interpreter is resolved by absolute path up front, because
    `path_only` must also govern how the child's own `command -v` answers,
    not only which tools a script happens to find.
    """
    assert _BASH_BIN is not None, "bash must be installed to run this suite"
    env = dict(os.environ)
    if path_only is not None:
        env["PATH"] = path_only
    elif path_prepend is not None:
        env["PATH"] = f"{path_prepend}:{env.get('PATH', '')}"
    return subprocess.run(
        [_BASH_BIN, "-c", _lib_snippet_script(snippet)],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )


# ---------------------------------------------------------------------------
# lib.sh: the kind-aware requirements and diagnosis, behaviorally.
# ---------------------------------------------------------------------------


def test_ssh_resolution_satisfies_remote_config_without_any_aws_value(
    tmp_path: Path,
) -> None:
    """KIND=ssh needs only the docker context: no id store, no AWS variable."""
    bin_dir = _fake_resolver_bin(tmp_path, _resolver_block(tmp_path, kind="ssh"))
    result = _run_snippet(
        "rd_resolve_instance_quiet\n"
        "rd_require_remote_config\n"
        'printf \'kind=%s ctx=%s\\n\' "$KIND" "$REMOTE_DOCKER_CONTEXT"\n',
        path_prepend=bin_dir,
    )
    assert result.returncode == 0, (
        f"ssh resolution must satisfy remote config; stderr={result.stderr[:400]!r}"
    )
    assert "kind=ssh" in result.stdout
    assert f"ctx={_RESOLVER_CONTEXT}" in result.stdout


def test_ssh_remote_config_still_demands_the_docker_context(tmp_path: Path) -> None:
    """The one requirement ssh keeps is REMOTE_DOCKER_CONTEXT."""
    block = _resolver_block(tmp_path, kind="ssh").replace(
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n", ""
    )
    bin_dir = _fake_resolver_bin(tmp_path, block)
    result = _run_snippet(
        "rd_resolve_instance_quiet\nunset "
        "REMOTE_DOCKER_CONTEXT\nrd_require_remote_config\n",
        path_prepend=bin_dir,
    )
    assert result.returncode != 0, (
        "a missing REMOTE_DOCKER_CONTEXT must still be refused"
    )
    assert "REMOTE_DOCKER_CONTEXT must be set" in result.stderr, (
        "the refusal must name the one variable ssh demands; "
        f"stderr={result.stderr[:400]!r}"
    )


def test_ec2_remote_config_demands_the_region_and_the_profile_with_no_default(
    tmp_path: Path,
) -> None:
    """KIND unset (EC2): the AWS variables have no default and the id comes from the
    id store."""
    bin_dir = _fake_resolver_bin(tmp_path, _resolver_block(tmp_path, kind="ec2"))
    missing = _run_snippet(
        "rd_resolve_instance_quiet\nrd_require_remote_config\n", path_prepend=bin_dir
    )
    assert missing.returncode != 0, "EC2 without AWS values must be refused"
    assert "REMOTE_AWS_REGION is required and has no default" in missing.stderr, (
        "the EC2 refusal must name the region and say it has no default; "
        f"stderr={missing.stderr[:400]!r}"
    )
    satisfied = _run_snippet(
        "REMOTE_AWS_REGION=us-east-1\n"
        "REMOTE_AWS_PROFILE=dev\n"
        "rd_resolve_instance_quiet\n"
        "rd_require_remote_config\n"
        "printf 'id=%s\\n' \"$REMOTE_INSTANCE_ID\"\n",
        path_prepend=bin_dir,
    )
    assert satisfied.returncode == 0, (
        f"EC2 with its values must pass; stderr={satisfied.stderr[:400]!r}"
    )
    assert "id=i-" in satisfied.stdout, "the id-store read feeds the requirement"


def test_azure_resolution_satisfies_remote_config_without_any_aws_value(
    tmp_path: Path,
) -> None:
    """KIND=azure needs only the docker context: no id store, no AWS variable,
    and the resolver leaves REMOTE_INSTANCE_ID unset (the block's empty
    certificate directory carries no id store to read)."""
    bin_dir = _fake_resolver_bin(tmp_path, _resolver_block(tmp_path, kind="azure"))
    snippet = (
        "rd_resolve_instance_quiet\n"
        "rd_require_remote_config\n"
        "printf 'kind=%s ctx=%s id=[%s]\\n'"
        ' "$KIND" "$REMOTE_DOCKER_CONTEXT" "${REMOTE_INSTANCE_ID-}"\n'
    )
    result = _run_snippet(snippet, path_prepend=bin_dir)
    assert result.returncode == 0, (
        f"azure resolution must satisfy remote config; stderr={result.stderr[:400]!r}"
    )
    assert "kind=azure" in result.stdout
    assert f"ctx={_RESOLVER_CONTEXT}" in result.stdout
    assert "id=[]" in result.stdout, "no EC2 id may be read for an azure engine"


def test_azure_remote_config_still_demands_the_docker_context(tmp_path: Path) -> None:
    """The one requirement azure keeps is REMOTE_DOCKER_CONTEXT."""
    block = _resolver_block(tmp_path, kind="azure").replace(
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n", ""
    )
    bin_dir = _fake_resolver_bin(tmp_path, block)
    result = _run_snippet(
        "rd_resolve_instance_quiet\nunset "
        "REMOTE_DOCKER_CONTEXT\nrd_require_remote_config\n",
        path_prepend=bin_dir,
    )
    assert result.returncode != 0, (
        "a missing REMOTE_DOCKER_CONTEXT must still be refused"
    )
    assert "REMOTE_DOCKER_CONTEXT must be set" in result.stderr, (
        "the refusal must name the one variable azure demands; "
        f"stderr={result.stderr[:400]!r}"
    )


def test_ssh_prereqs_skip_the_aws_tools(tmp_path: Path) -> None:
    """KIND=ssh: rd_check_prereqs passes with neither aws tool on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    result = _run_snippet(
        "KIND=ssh\nrd_check_prereqs\nprintf 'ok\\n'\n", path_only=str(bin_dir)
    )
    assert result.returncode == 0, (
        f"ssh prereqs must not demand the aws tools; stderr={result.stderr[:400]!r}"
    )
    assert "ok" in result.stdout


def test_ec2_prereqs_still_demand_the_aws_tools(tmp_path: Path) -> None:
    """KIND unset: the missing aws CLI is refused exactly as before."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    result = _run_snippet("rd_check_prereqs\n", path_only=str(bin_dir))
    assert result.returncode != 0, "EC2 prereqs must still demand aws"
    assert "aws" in result.stderr, (
        f"the refusal must name the missing tool; stderr={result.stderr[:400]!r}"
    )


def test_azure_prereqs_demand_az_alone(tmp_path: Path) -> None:
    """KIND=azure: the missing az CLI is refused with the brew hint, and once
    az is present the prereqs pass with neither aws tool on PATH -- an azure
    engine opens no AWS session, so the aws pair is not demanded of it."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    missing = _run_snippet("KIND=azure\nrd_check_prereqs\n", path_only=str(bin_dir))
    assert missing.returncode != 0, "azure prereqs must demand az"
    assert "'az' is required" in missing.stderr, (
        f"the refusal must name the missing tool; stderr={missing.stderr[:400]!r}"
    )
    assert "brew install azure-cli" in missing.stderr, (
        f"the refusal must carry the install hint; stderr={missing.stderr[:400]!r}"
    )
    az = bin_dir / "az"
    az.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    az.chmod(0o755)
    satisfied = _run_snippet(
        "KIND=azure\nrd_check_prereqs\nprintf 'ok\\n'\n", path_only=str(bin_dir)
    )
    assert satisfied.returncode == 0, (
        f"azure prereqs must demand az alone; stderr={satisfied.stderr[:400]!r}"
    )
    assert "ok" in satisfied.stdout


def test_engine_diagnosis_for_ssh_names_the_forward_and_never_the_aws_path(
    tmp_path: Path,
) -> None:
    """Behavioral, with aws present and failing: ssh never reads that as an
    expired SSO session and never speaks of the SSM forward."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    docker.chmod(0o755)
    aws = bin_dir / "aws"
    aws.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    aws.chmod(0o755)
    result = _run_snippet(
        "KIND=ssh\n"
        "INSTANCE=fake-inst\n"
        "REMOTE_DOCKER_CONTEXT=general-dev-fake-inst\n"
        "rd_engine_diagnosis general-dev-fake-inst\n",
        path_only=str(bin_dir),
    )
    assert result.returncode == 0, (
        f"diagnosis must answer; stderr={result.stderr[:400]!r}"
    )
    out = result.stdout
    assert "ssh forward" in out, (
        f"the ssh branch must name the ssh forward; got {out!r}"
    )
    assert "make connect-refresh INSTANCE=fake-inst" in out, (
        f"the ssh remedy must name the refresh; got {out!r}"
    )
    assert "aws sso login" not in out, (
        f"ssh must never send the operator to aws sso login; got {out!r}"
    )
    assert "SSM port forward" not in out, (
        f"ssh must never speak of the SSM session; got {out!r}"
    )


def test_engine_diagnosis_for_azure_names_the_relay_forward_and_never_the_aws_path(
    tmp_path: Path,
) -> None:
    """Behavioral, with aws present and failing: azure never reads that as an
    expired SSO session, names the relay forward to the resolved context's
    endpoint, and offers the refresh remedy."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    docker.chmod(0o755)
    aws = bin_dir / "aws"
    aws.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    aws.chmod(0o755)
    result = _run_snippet(
        "KIND=azure\n"
        "INSTANCE=fake-inst\n"
        "REMOTE_DOCKER_CONTEXT=general-dev-fake-inst\n"
        "rd_engine_diagnosis general-dev-fake-inst\n",
        path_only=str(bin_dir),
    )
    assert result.returncode == 0, (
        f"diagnosis must answer; stderr={result.stderr[:400]!r}"
    )
    out = result.stdout
    assert "relay forward" in out, (
        f"the azure branch must name the relay forward; got {out!r}"
    )
    assert "general-dev-fake-inst" in out, (
        f"the relay diagnosis names the resolved context; got {out!r}"
    )
    assert "make connect-refresh INSTANCE=fake-inst" in out, (
        f"the azure remedy must name the refresh; got {out!r}"
    )
    assert "aws sso login" not in out, (
        f"azure must never send the operator to aws sso login; got {out!r}"
    )
    assert "expired" not in out, (
        "azure must never read a failing aws call as its own expired session; got "
        f"{out!r}"
    )
    assert "SSM port forward" not in out, (
        f"azure must never speak of the SSM session; got {out!r}"
    )


def test_engine_diagnosis_ec2_path_still_names_the_sso_remedy(tmp_path: Path) -> None:
    """The other side of the guard: KIND unset, aws failing, reads as an
    expired session exactly as before."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    docker = bin_dir / "docker"
    docker.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    docker.chmod(0o755)
    # aws is installed but its sts call fails, which is the exact condition
    # the EC2 branch reads as an expired session.
    aws = bin_dir / "aws"
    aws.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    aws.chmod(0o755)
    result = _run_snippet(
        "REMOTE_AWS_PROFILE=dev\n"
        "REMOTE_AWS_REGION=us-east-1\n"
        "REMOTE_DOCKER_CONTEXT=general-dev-fake-inst\n"
        "rd_engine_diagnosis general-dev-fake-inst\n",
        path_only=str(bin_dir),
    )
    assert result.returncode == 0, (
        f"diagnosis must answer; stderr={result.stderr[:400]!r}"
    )
    out = result.stdout
    assert "has expired" in out and "aws sso login --profile dev" in out, (
        f"the EC2 path keeps its sso remedy; got {out!r}"
    )
    assert "ssh forward" not in out


def _dropped_forward_diagnosis(
    tmp_path: Path, kind: str, engine: str, *, aws_exit: int | None = None
) -> str:
    """What `rd_engine_diagnosis` says for a forward of `kind` that has dropped.

    `engine` is the ENGINE a profile target pins, empty for none. With `aws_exit`
    the machine has an `aws` that exits with it, which the EC2 branch reads as a
    live or an expired SSO session; without it there is no `aws`, so the EC2
    branch reaches the dropped-forward text itself.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    stand_ins = {"docker": 0}
    if aws_exit is not None:
        stand_ins["aws"] = aws_exit
    for name, status in stand_ins.items():
        tool = bin_dir / name
        tool.write_text(f"#!/bin/sh\nexit {status}\n", encoding="utf-8")
        tool.chmod(0o755)
    result = _run_snippet(
        f"ENGINE={engine}\n"
        f"KIND={kind}\n"
        "INSTANCE=fake-inst\n"
        "REMOTE_INSTANCE_ID=i-fake\n"
        "REMOTE_AWS_PROFILE=dev\n"
        "REMOTE_AWS_REGION=us-east-1\n"
        "REMOTE_DOCKER_CONTEXT=general-dev-fake-inst\n"
        "rd_engine_diagnosis general-dev-fake-inst\n",
        path_only=str(bin_dir),
    )
    assert result.returncode == 0, (
        f"diagnosis must answer; stderr={result.stderr[:400]!r}"
    )
    return result.stdout


@pytest.mark.parametrize("engine", ["", "fake-inst"])
@pytest.mark.parametrize("kind", ["ec2", "ssh", "azure", "gcp"])
def test_a_dropped_forward_is_never_sent_to_make_remote(
    tmp_path: Path, kind: str, engine: str
) -> None:
    """A dropped forward is reopened by the target that reopens the tunnel.

    `make remote` also makes the engine the machine's active docker context, which
    reopening a forward does not need and a profile's run, aimed at its engine by
    name, must not do.
    """
    out = _dropped_forward_diagnosis(tmp_path, kind, engine)

    assert "make remote" not in out, out
    assert "make connect-refresh INSTANCE=fake-inst" in out, out


@pytest.mark.parametrize(
    ("engine", "open_remedy"),
    [
        ("", "make connect-start"),
        ("fake-inst", "make connect-start INSTANCE=fake-inst"),
    ],
)
@pytest.mark.parametrize("kind", ["ec2", "ssh", "azure", "gcp"])
def test_a_dropped_forward_also_names_the_target_that_opens_one_from_nothing(
    tmp_path: Path, kind: str, engine: str, open_remedy: str
) -> None:
    """`connect-refresh` re-runs a recorded command, so it fails when no forward was
    ever opened; the diagnosis names `connect-start` beside it for that case."""
    out = _dropped_forward_diagnosis(tmp_path, kind, engine)

    refresh = "make connect-refresh INSTANCE=fake-inst"
    assert f"{refresh} reopens it, or {open_remedy} if none was ever opened" in out, out


def test_a_dropped_ssm_forward_says_its_idle_timeout_ends_an_unused_forward(
    tmp_path: Path,
) -> None:
    out = _dropped_forward_diagnosis(tmp_path, "ec2", "")

    assert "SSM port forward" in out and "dropped" in out, out
    assert "idle timeout" in out, out


@pytest.mark.parametrize(
    ("engine", "remedy"),
    [
        ("", "make connect-start"),
        ("fake-inst", "make connect-start INSTANCE=fake-inst"),
    ],
)
def test_an_expired_sso_session_is_sent_to_connect_start_never_to_make_remote(
    tmp_path: Path, engine: str, remedy: str
) -> None:
    out = _dropped_forward_diagnosis(tmp_path, "ec2", engine, aws_exit=1)

    assert "aws sso login --profile dev, then " + remedy in out, out
    assert "make remote" not in out, out


def test_engine_diagnosis_ssh_branch_text_is_forward_only() -> None:
    """Static: the ssh branch itself names ENGINE_ENDPOINT and no EC2 value.

    The branch guard reads the kind through `rd_engine_kind`, the one
    predicate in lib.sh since the P4 kind refusals centralized it -- the
    same text every other kind-aware site in the library now reads.
    """
    body = _sh_function_body("rd_engine_diagnosis", _lib_text())
    branch_at = body.index('if [ "$(rd_engine_kind)" = "ssh" ]; then')
    branch = body[branch_at : body.index("return 0", branch_at)]
    assert "ENGINE_ENDPOINT" in branch, "the ssh diagnosis names the resolved endpoint"
    assert "$reopen_remedy" in branch, (
        "the ssh diagnosis names the refresh and the open"
    )
    assert "REMOTE_INSTANCE_ID" not in branch, (
        "the ssh diagnosis never names the EC2 id"
    )
    assert "aws sso" not in branch, "the ssh diagnosis never names the sso login"
    assert "SSM" not in branch, "the ssh diagnosis never speaks of the SSM session"


def test_engine_diagnosis_azure_branch_text_is_relay_only() -> None:
    """Static: the azure branch names the resolved context's relay endpoint and
    nothing the kind has no counterpart for -- no EC2 id, no ssh endpoint, no
    sso login, no SSM session."""
    body = _sh_function_body("rd_engine_diagnosis", _lib_text())
    branch_at = body.index('if [ "$(rd_engine_kind)" = "azure" ]; then')
    branch = body[branch_at : body.index("return 0", branch_at)]
    assert "REMOTE_DOCKER_CONTEXT" in branch, (
        "the azure diagnosis names the resolved context the relay serves"
    )
    assert "relay forward" in branch, "the azure diagnosis names the relay forward"
    assert "$reopen_remedy" in branch, (
        "the azure diagnosis names the refresh and the open"
    )
    assert "REMOTE_INSTANCE_ID" not in branch, (
        "the azure diagnosis never names the EC2 id"
    )
    assert "ENGINE_ENDPOINT" not in branch, (
        "the azure diagnosis names the context, never the ssh engine's endpoint"
    )
    assert "aws sso" not in branch, "the azure diagnosis never names the sso login"
    assert "SSM" not in branch, "the azure diagnosis never speaks of the SSM session"


def test_engine_diagnosis_ec2_tail_names_the_instance_and_the_reopen_remedy() -> None:
    """The SSM tail, after the other kinds have returned, names the EC2 id and
    the refresh and the open that bring the forward back."""
    body = _sh_function_body("rd_engine_diagnosis", _lib_text())
    tail_at = body.index("the SSM port forward to %s has dropped")
    tail = body[tail_at:]
    assert "$REMOTE_INSTANCE_ID" in tail
    assert "$reopen_remedy" in tail


# ---------------------------------------------------------------------------
# container.sh: static pins over the script text.
# ---------------------------------------------------------------------------


def test_ensure_secrets_current_probes_the_store_only_for_the_store_kinds() -> None:
    """The store probe is a gcp question; ssh, ec2 and azure return before it.

    An ssh engine has no store behind it, and an ec2 or an azure engine's
    container is seeded the transformed payload at build time, fresh on every
    rebuild, so none of the three has a store copy of shell.env to compare
    against or to refresh: all three return from the same branch, before any
    store probe, and neither the EC2 Parameter Store arm nor the azure Key
    Vault arm remains for a fourth to join.
    """
    body = _sh_function_body("rdc_ensure_secrets_current", _container_text())
    require_at = body.index("rd_require_remote_config")
    case_at = body.index('case "$(rd_engine_kind)" in')
    seeded_at = body.index("ssh | ec2 | azure)")
    gcp_at = body.index("rd_require_cmd gcloud")
    assert require_at < case_at < seeded_at < gcp_at, (
        "the seeded kinds must return from one branch that sits between the "
        "remote requirements and the store arms"
    )
    seeded_branch = body[seeded_at : body.index(";;", seeded_at)]
    assert "rd_aws" not in seeded_branch, "the seeded kinds' branch makes no AWS call"
    assert "describe-parameters" not in seeded_branch, (
        "the seeded kinds' branch makes no store call"
    )
    assert "volume" in seeded_branch, (
        "the branch states that config seeds into the volume at build time"
    )
    assert "rebuild" in seeded_branch, (
        "the branch states the payload is fresh on every rebuild"
    )
    assert "describe-parameters" not in body, (
        "the EC2 Parameter Store probe is removed, so no arm of the case "
        "describes parameters: the store kinds probe their own stores alone"
    )
    for store_word in ("keyvault", "vault", "az login", "rd_require_cmd az"):
        assert store_word not in body, (
            f"no arm of the case reaches a Key Vault ({store_word!r} found): the "
            "azure arm is removed with its store"
        )
    assert body.count("push-secrets.sh") == 1, (
        "the one publish call is the shared tail's, reached by the store kinds only"
    )


def test_seed_volume_writes_the_payload_for_every_kind_that_seeds() -> None:
    """The payload seed is one mechanism for the local file's remote flavor, after the
    clone, and writes shell.env alone.

    The clone is `rdc_seed_volume`'s (the checkout's, or origin's for a remote engine);
    what the container is told besides is `rdc_seed_environment`'s: the local engine's
    shell.env as it is, the transformed payload for every remote kind whose container
    reads the seeded volume (ssh, ec2 and azure), and nothing for the one kind that
    still bootstraps from its store at postCreate (gcp). The build path carries no
    branch keyed on ec2 or azure: an EC2 build and an azure build reach the same seed
    call an SSH build reaches.
    """
    container = _container_text()
    seed = _sh_function_body("rdc_seed_volume", container)
    clone_at = seed.index("rdc_seed_clone_from_origin")
    environment_at = seed.index("rdc_seed_environment")
    ok_at = seed.index('rd_ok "checkout seeded')
    assert clone_at < environment_at < ok_at, (
        "the environment is seeded after the clone succeeds, and before the build "
        "reports it"
    )

    environment = _sh_function_body("rdc_seed_environment", container)
    local_at = environment.index('"$(rdc_backend)" != "remote"')
    payload_at = environment.index("rdc_seed_config_payload")
    assert local_at < payload_at, (
        "the payload seed is the remote arm, one call shared by every seeded kind"
    )
    for seeded_kind in ("ec2", "azure"):
        assert seeded_kind not in environment, (
            f"no branch of the seed path is keyed on {seeded_kind}: a "
            f"{seeded_kind} build takes the same seed the ssh build takes, and "
            "the case keys on the kind that still bootstraps from a store instead"
        )
    assert "gcp" in environment, (
        "the gcp kind is named as the exception that seeds nothing, until its "
        "kind's unit seeds it too"
    )

    prereqs = _sh_function_body("rdc_build_prereqs", container)
    for seeded_kind in ("ec2", "azure"):
        assert seeded_kind not in prereqs, (
            f"no branch of the build prerequisites is keyed on {seeded_kind}: a "
            f"{seeded_kind} build requires shell.env like every kind that seeds "
            "it, and the case keys on the kind that still bootstraps from a "
            "store instead"
        )
    assert "rdc_require_shell_env" in prereqs, (
        "the build requires the file it seeds, whatever the engine"
    )

    write_override = _sh_function_body("rdc_write_override_config", container)
    for seeded_kind in ("ec2", "azure"):
        assert seeded_kind not in write_override, (
            f"no case of the build override is keyed on {seeded_kind}: the "
            "override carries no store address for any kind whose container "
            "reads the seeded copy"
        )

    origin_clone = _sh_function_body("rdc_seed_clone_from_origin", container)
    assert "shell.env" not in origin_clone, (
        "the remote clone heredoc must carry no payload write: the payload is the "
        "seed arm's alone"
    )

    payload = _sh_function_body("rdc_seed_config_payload", container)
    assert "write_shell_env_payload" in payload, (
        "the payload is the shared transform's output"
    )
    assert "mktemp" in payload and "umask 077" in payload, (
        "the payload is rendered under a private temp directory"
    )
    assert "rdc_seed_shell_env" in payload, "it is carried in by the one shell.env seed"

    seed_env = _sh_function_body("rdc_seed_shell_env", container)
    assert 'docker run --rm -i -v "${volume}:${CONTAINER_WORKSPACES_ROOT}"' in seed_env
    assert '< "$source"' in seed_env, (
        "the values ride the seed container's stdin, not an argv"
    )
    assert "umask 077" in seed_env and 'chown "$2"' in seed_env, (
        "the seeded file is private and handed to the container user"
    )
    assert "rd_fail" in seed_env and "rdc_discard_volume" not in container, (
        "a failed write diagnoses, like the clone failure; the volume it leaves is the "
        "unfinished one the script's exit removes (tests/test_build_failures.py runs "
        "both failures)"
    )
    assert "RDC_UNFINISHED_VOLUME" in _sh_function_body(
        "rdc_create_volume", container
    ), "the volume is unfinished from the moment it is made"
    assert "RDC_UNFINISHED_VOLUME" not in seed, (
        "a finished seed does not finish the volume: no container mounts it until "
        "devcontainer up "
        "has succeeded (tests/test_build_failures.py runs a build that stops before "
        "that)"
    )
    build = _sh_function_body("rdc_build", container)
    assert build.index("rd_devcontainer_up") < build.index(
        'RDC_UNFINISHED_VOLUME=""'
    ), "the volume is finished once devcontainer up has succeeded, and not before"


def test_up_refresh_uses_the_forwards_cli_for_ssh() -> None:
    """The ssh refresh drives `forwards open` with the ssh flag form; the ssm
    branch drives the same daemonized opener with the instance-id flag form,
    and keeps its sso remedy -- no foreground `transport connect` anywhere,
    because one idles until interrupted and turns a Ctrl-C into a false
    success against a forward that has just closed."""
    body = _sh_function_body("rdc_up", _container_text())
    ssh_at = body.index(
        'if [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "ssh" ]'
    )
    ssm_at = body.index('elif [ "$backend" = "remote" ]', ssh_at)
    ssh_branch = body[ssh_at:ssm_at]
    assert "devcontainer_config.forwards open" in ssh_branch
    for flag in ("--name", "--host", "--port", "--user", "--docker-addr", "--context"):
        assert flag in ssh_branch, f"the ssh refresh must carry the {flag} flag"
    assert "$ENGINE_HOST" in ssh_branch and "$ENGINE_USER" in ssh_branch, (
        "the flags come from the resolved block"
    )
    assert "transport connect" not in ssh_branch
    assert "aws sso login" not in ssh_branch, (
        "no aws sso login remedy in the ssh branch"
    )

    ssm_branch = body[ssm_at : body.index("\n    else\n", ssm_at)]
    assert "devcontainer_config.forwards open" in ssm_branch, (
        "the ssm refresh must run the daemonized opener connect-start runs"
    )
    for flag in ("--instance-id", "--context", "--profile", "--region"):
        assert flag in ssm_branch, f"the ssm refresh must carry the {flag} flag"
    # The negative pin reads code, not the comment that explains the rule --
    # the same non-comment discipline _non_comment_transport_call_sites applies.
    ssm_code = "\n".join(
        line for line in ssm_branch.splitlines() if not line.strip().startswith("#")
    )
    assert "transport connect" not in ssm_code, (
        "no bare `transport connect` foreground invocation may remain: it idles "
        "until interrupted, so an up against a dead forward blocks forever"
    )
    assert "aws sso login" in ssm_branch, (
        "the sso remedy belongs to the ssm branch alone"
    )

    # The Windows guidance is keyed on a unix-path docker_addr inside rdc_up.
    assert 'case "${ENGINE_DOCKER_ADDR:-}" in' in body
    assert "tcp://localhost:2375" in body, (
        "the guidance names the tcp destination a Windows endpoint needs"
    )


# The branches of `rdc_up` that open a remote engine's forward, by kind: the line that
# opens each, and how many lines of its failure message send a person to a target (an
# authentication failure and the plain reopen each have one; the ssm branch has the
# stopped-instance line).
_UP_BRANCHES = {
    "ssh": ('if [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "ssh" ]', 1),
    "azure": ('elif [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "azure" ]', 2),
    "gcp": ('elif [ "$backend" = "remote" ] && [ "$(rd_engine_kind)" = "gcp" ]', 2),
    "ssm": ('elif [ "$backend" = "remote" ]; then', 1),
}


def _up_branch_code(kind: str) -> list[str]:
    """The lines of `rdc_up`'s branch for `kind` that are not comments."""
    body = _sh_function_body("rdc_up", _container_text())
    starts = [body.index(marker) for marker, _count in _UP_BRANCHES.values()]
    start = body.index(_UP_BRANCHES[kind][0])
    later = [at for at in starts if at > start]
    end = min(later) if later else body.index("\n    else\n", start)
    lines = body[start:end].splitlines()
    return [line for line in lines if not line.lstrip().startswith("#")]


@pytest.mark.parametrize("kind", list(_UP_BRANCHES))
def test_every_up_failure_remedy_opens_a_forward_from_nothing_or_reopens_one(
    kind: str,
) -> None:
    """A failed `forwards open` is followed by one remedy that works on a first open.

    The branch has just failed to open the forward, which writes no record, and
    `connect-refresh` re-runs a recorded command, so on a first-ever open it answers
    that there is nothing to refresh. Each line of the failure message that names the
    refresh, or says it reopens from a recorded command, names `connect-start` beside
    it, either through `rdc_open_forward_remedy` or in the line itself, and none names
    `make remote`, which also makes the engine the machine's active docker context.
    """
    code = _up_branch_code(kind)

    def names_the_pair(line: str) -> bool:
        return "$(rdc_open_forward_remedy)" in line or (
            "make connect-start" in line and "make connect-refresh" in line
        )

    alone = [
        line
        for line in code
        if ("make connect-refresh" in line or "recorded command" in line)
        and not names_the_pair(line)
    ]
    assert alone == [], f"lines that send a first-ever open to a refresh: {alone}"
    pair = [line for line in code if names_the_pair(line)]
    assert len(pair) == _UP_BRANCHES[kind][1], (
        f"the {kind} failure message names the target pair on "
        f"{_UP_BRANCHES[kind][1]} line(s); got {pair}"
    )
    assert not [line for line in code if "make remote" in line]


def test_the_open_forward_remedy_names_both_targets_for_the_instance() -> None:
    """`connect-start` opens a forward from nothing, `connect-refresh` re-runs the
    recorded command of one that was open before, and the first comes first because a
    failed open writes no record to refresh."""
    function = _sh_function_body("rdc_open_forward_remedy", _container_text())

    result = _run_snippet(
        f"rdc_open_forward_remedy() {{{function}}}\n"
        "INSTANCE=fake-inst\n"
        "rdc_open_forward_remedy\n"
    )

    assert result.returncode == 0, result.stderr[:400]
    text = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout)
    start = "make connect-start INSTANCE=fake-inst"
    refresh = "make connect-refresh INSTANCE=fake-inst"
    assert start in text and refresh in text, text
    assert text.index(start) < text.index(refresh), text
    assert "re-runs the recorded command of a forward that was open before" in text
    assert "make remote" not in text


def test_status_backend_line_is_kind_aware_and_never_reads_the_ec2_id_for_ssh() -> None:
    """The ssh Backend line reports the endpoint; the EC2 line keeps the id.

    `make status ENGINE=<ssh engine>` runs under `set -u`, and lib.sh's
    resolver deliberately leaves REMOTE_INSTANCE_ID unset for an ssh engine
    (there is no EC2 id behind it), so a bare reference in the ssh branch
    would end the run before the report printed. The parenthetical engine
    identifier is the resolved endpoint there, and the EC2 branch keeps the
    bare id exactly as it always read.
    """
    body = _sh_function_body("rdc_status", _container_text())
    case_at = body.index('case "$(rd_engine_kind)" in')
    ssh_branch = body[
        body.index("      ssh)", case_at) : body.index("      azure)", case_at)
    ]
    assert "ENGINE_ENDPOINT" in ssh_branch, (
        "the ssh Backend line must identify the engine by its resolved endpoint"
    )
    assert "REMOTE_INSTANCE_ID" not in ssh_branch, (
        "the resolver leaves REMOTE_INSTANCE_ID unset for an ssh engine; a bare "
        "reference under set -u would abort `make status ENGINE=<ssh engine>`"
    )
    azure_branch = body[
        body.index("      azure)", case_at) : body.index("      *)", case_at)
    ]
    assert "REMOTE_INSTANCE_ID" not in azure_branch, (
        "the resolver leaves REMOTE_INSTANCE_ID unset for an azure engine too; a bare "
        "reference under set -u would abort `make status INSTANCE=<azure instance>`"
    )
    ec2_branch = body[body.index("      *)", case_at) : body.index("    esac", case_at)]
    assert "REMOTE_INSTANCE_ID" in ec2_branch, (
        "the EC2 Backend line keeps the instance id"
    )
    assert "${REMOTE_INSTANCE_ID:-" in ec2_branch, (
        "the id is read defaulted: the resolver unsets REMOTE_INSTANCE_ID for an EC2 "
        "instance that was never linked, and a bare reference under set -u would abort "
        "`make status` for exactly that instance"
    )


def test_dispatch_prelude_assigns_only_the_store_kinds_addressing() -> None:
    """The dispatch prelude carries no Parameter Store prefix, no vault name and
    no ec2 or azure arm.

    The prefix's readers were the EC2 publish and the container environment
    entry, and the vault name's readers were the azure publish, the azure
    staleness probe and the azure container environment entry; all are gone
    with their stores, so the prelude assigns only what the gcp container's
    postCreate bootstrap reads: the gcp trio, from the engine address record
    the deploy wrote. A `set -u` run of `make status ENGINE=<ssh engine>`
    dereferences no prefix, because none is in the script.
    """
    text = _container_text()
    assert hits_in(text) == [], (
        "container.sh names no interface the profile build superseded: no "
        "Parameter Store prefix and no vault name is read, cleared or exported "
        "anywhere in it, their readers having been retired with the stores (the "
        "list is tests/data/superseded-references.txt)"
    )
    prelude_at = text.index("if rd_resolve_instance_quiet; then")
    # The inner fi is four-space indented, so the first `\n  fi\n` from the
    # prelude on is the prelude's own two-space fi; the boundary newline is
    # also the one ending the inner fi's line, so the slice must carry the
    # match itself to include that inner line.
    end_at = text.index("\n  fi\n", prelude_at) + len("\n  fi\n")
    prelude = text[prelude_at:end_at]
    for seeded_kind in ("ec2", "azure"):
        assert seeded_kind not in prelude, (
            f"the prelude carries no arm keyed on {seeded_kind}: the kind needs "
            "no store addressing, because its container is seeded at build time"
        )
    gcp_arm_at = prelude.index('[ "$(rd_engine_kind)" = "gcp" ]')
    gcp_arm = prelude[gcp_arm_at:]
    assert "gcp-secrets-prefix" in gcp_arm and "gcp-project-id" in gcp_arm, (
        "the gcp trio comes from the engine address record's one reader"
    )


# ---------------------------------------------------------------------------
# config-payload.sh: the transform, behaviorally.
# ---------------------------------------------------------------------------


def _run_write_shell_env_payload(
    tmp_path: Path,
    source_env: Path | None,
    project_name: str,
    *,
    repo_root: Path | None = None,
    dest_name: str = "payload-dest",
) -> subprocess.CompletedProcess[str]:
    """Render a payload the way a caller of the helper would.

    `source_env` pins the source explicitly; `None` leaves it unset so the
    helper's own default answers, which is the shape the ssh seed's call
    takes. `repo_root` points the helper at a fixture repository the default
    resolves against, set before the helper is sourced because that is when
    its default evaluates. The child environment is stripped of the three
    variables either way, so nothing this machine leaks can pose as a
    caller-provided value.
    """
    dest = tmp_path / dest_name
    pin_lines = f'SHELL_ENV_SOURCE="{source_env}"\n' if source_env is not None else ""
    root_line = f'REPO_ROOT="{repo_root}"\n' if repo_root is not None else ""
    script = (
        "set -euo pipefail\n"
        f'source "{_LIB_SH}"\n'
        f"{root_line}"
        f'source "{_CONFIG_PAYLOAD_SH}"\n'
        f"{pin_lines}"
        f'PROJECT_NAME="{project_name}"\n'
        f'write_shell_env_payload "{dest}"\n'
    )
    assert _BASH_BIN is not None
    env = dict(os.environ)
    env.pop("CONTAINER_WORKSPACES_ROOT", None)
    env.pop("SHELL_ENV_SOURCE", None)
    env.pop("REPO_ROOT", None)
    return subprocess.run(
        [_BASH_BIN, "-c", script],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )


def _fixture_env_text(marker: str | None = None) -> str:
    """The fixture shell.env every payload test renders from.

    `marker`, when given, rides an ordinary pass-through export, so two
    fixture trees rendered from this one template can be told apart in the
    output -- the property the override test observes.
    """
    marker_line = f"export FIXTURE_MARKER='{marker}'\n" if marker is not None else ""
    return (
        "# a leading comment\n"
        "\n"
        "export HOST_PROXY='true'\n"
        "export HOST_PROXY_URL='http://proxy.example.com:8080'\n"
        "export HTTP_PROXY='http://proxy.example.com:8080'\n"
        "export HTTPS_PROXY='http://proxy.example.com:8080'\n"
        "export http_proxy='http://proxy.example.com:8080'\n"
        "export https_proxy='http://proxy.example.com:8080'\n"
        "export NO_PROXY='localhost'\n"
        "export no_proxy='localhost'\n"
        'export PATH="$HOME/.asdf/shims:$PATH"\n'
        'export PATH="$HOME/.localscripts/bin:$PATH"\n'
        "export BASH_ENV='/local/path/shell.env'\n"
        "export LOCAL_DOCKER_CONTEXT='orbstack'\n"
        "export REMOTE_AWS_REGION='us-east-1'\n"
        f"{marker_line}"
    )


def _write_fixture_source(tmp_path: Path) -> Path:
    source_env = tmp_path / "shell.env"
    source_env.write_text(_fixture_env_text(), encoding="utf-8")
    return source_env


def _write_fixture_repo(tmp_path: Path, *, name: str) -> tuple[Path, Path]:
    """A repository-shaped fixture tree, the layout the helper's source
    default names: `<root>/shell.env`. The tree's content carries the `name`
    as its marker, so a render can be pinned to one tree or another. Returns
    the root and the shell.env path.
    """
    root = tmp_path / f"repo-{name}"
    root.mkdir(parents=True, exist_ok=True)
    source_env = root / "shell.env"
    source_env.write_text(_fixture_env_text(name), encoding="utf-8")
    return root, source_env


def test_shell_env_payload_applies_the_remote_transform(tmp_path: Path) -> None:
    """HOST_PROXY forced off, BASH_ENV repointed, the noise stripped, the
    untouched lines through, and nothing but shell.env written."""
    source_env = _write_fixture_source(tmp_path)
    result = _run_write_shell_env_payload(tmp_path, source_env, "general-dev")
    assert result.returncode == 0, (
        f"write_shell_env_payload must succeed; stderr={result.stderr[:400]!r}"
    )

    dest = tmp_path / "payload-dest"
    transformed = (dest / "shell.env").read_text(encoding="utf-8")
    assert "export HOST_PROXY='false'" in transformed
    assert "export BASH_ENV='/workspaces/general-dev/shell.env'" in transformed, (
        "BASH_ENV is repointed at the remote workspace copy"
    )
    for gone in (
        "HOST_PROXY_URL",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "http_proxy",
        "https_proxy",
        "NO_PROXY",
        "no_proxy",
        ".asdf",
        ".localscripts",
    ):
        assert gone not in transformed, f"{gone} must be stripped"
    assert "#" not in transformed, "comment lines are stripped"
    assert all(line.strip() for line in transformed.splitlines()), (
        "blank lines are stripped"
    )
    assert "export LOCAL_DOCKER_CONTEXT='orbstack'" in transformed, (
        "unrelated lines pass through"
    )
    assert "export REMOTE_AWS_REGION='us-east-1'" in transformed, (
        "unrelated lines pass through"
    )
    assert sorted(path.name for path in dest.iterdir()) == ["shell.env"], (
        "the payload is the one file: a container's configuration is its profile's"
    )


def test_shell_env_payload_fails_fast_on_a_missing_source(tmp_path: Path) -> None:
    result = _run_write_shell_env_payload(
        tmp_path, tmp_path / "no-such-shell.env", "general-dev"
    )
    assert result.returncode != 0, "a missing shell.env must fail the render"
    assert "shell.env not found" in result.stderr, f"stderr={result.stderr[:400]!r}"


def test_shell_env_payload_defaults_to_the_repository_source(tmp_path: Path) -> None:
    """With no caller-provided source, the payload renders from the
    repository's own shell.env -- byte-identical to the render an explicit
    pin of the same file produces.

    This is the shape container.sh's ssh seed call takes: REPO_ROOT is the
    only thing it has, SHELL_ENV_SOURCE is unset, and the helper's own
    default must answer for the file. It is the exact gap the first real
    `make build ENGINE=<ssh engine>` fell into.
    """
    root, source_env = _write_fixture_repo(tmp_path, name="defaulted")
    explicit = _run_write_shell_env_payload(
        tmp_path, source_env, "general-dev", repo_root=root
    )
    defaulted = _run_write_shell_env_payload(
        tmp_path, None, "general-dev", repo_root=root, dest_name="payload-defaulted"
    )
    assert explicit.returncode == 0, (
        f"the pinned render must succeed; stderr={explicit.stderr[:400]!r}"
    )
    assert defaulted.returncode == 0, (
        f"the defaulted render must succeed; stderr={defaulted.stderr[:400]!r}"
    )

    pinned_env = (tmp_path / "payload-dest" / "shell.env").read_text(encoding="utf-8")
    defaulted_env = (tmp_path / "payload-defaulted" / "shell.env").read_text(
        encoding="utf-8"
    )
    assert defaulted_env == pinned_env, (
        "the defaulted render must be byte-identical to the pinned one"
    )
    assert "export FIXTURE_MARKER='defaulted'" in defaulted_env, (
        "the defaulted render must carry the repository tree's own content"
    )


def test_shell_env_payload_explicit_source_wins_over_the_default(
    tmp_path: Path,
) -> None:
    """A caller that pins the source renders from it, not from the tree
    REPO_ROOT names: the `:=` default may only fill an unset variable."""
    root_a, _shell_a = _write_fixture_repo(tmp_path, name="repo-a")
    _root_b, source_b = _write_fixture_repo(tmp_path, name="repo-b")
    result = _run_write_shell_env_payload(
        tmp_path, source_b, "general-dev", repo_root=root_a
    )
    assert result.returncode == 0, (
        f"the overridden render must succeed; stderr={result.stderr[:400]!r}"
    )

    transformed = (tmp_path / "payload-dest" / "shell.env").read_text(encoding="utf-8")
    assert "export FIXTURE_MARKER='repo-b'" in transformed, (
        "the pinned source's content must reach the payload"
    )
    assert "repo-a" not in transformed, (
        "the tree REPO_ROOT names must not leak into an overridden render"
    )


def test_push_secrets_consumes_the_one_shared_transform() -> None:
    """The sed rules live in config-payload.sh; push-secrets.sh sources them."""
    text = _push_secrets_text()
    assert "config-payload.sh" in text, (
        "push-secrets.sh must source the shared transform"
    )
    assert "write_shell_env_payload" in text, "every publish source comes from it"
    assert "s|^export HOST_PROXY=" not in text, (
        "the inline transform is gone; a second copy would drift from the seed's"
    )


def test_the_payload_heredoc_round_trips_values_with_quotes(tmp_path: Path) -> None:
    """The seed's write discipline actually round-trips: an rdc_sh_escape'd
    multi-line value carrying a raw single quote survives the heredoc intact.

    Runs the exact two steps the seed runs -- escape on this side, write
    inside the heredoc -- against the local sh instead of a docker run,
    which is the only part of the seed this hermetic file cannot execute.
    """
    container = _container_text()
    # container.sh cannot be sourced (its prelude resolves and dispatches);
    # the one function this test needs is lifted out of it, verbatim.
    escape_fn = (
        f"rdc_sh_escape() {{\n{_sh_function_body('rdc_sh_escape', container)}\n}}\n"
    )
    raw = 'export QUOTED="it\'s escaped"\nexport LAST=1\n'
    raw_file = tmp_path / "raw.env"
    raw_file.write_text(raw, encoding="utf-8")
    out_file = tmp_path / "round-tripped.env"
    script = (
        "set -euo pipefail\n"
        f"{escape_fn}"
        f'esc_env="$(rdc_sh_escape "$(cat "{raw_file}")")"\n'
        "sh -s <<PAYLOAD\n"
        f"printf '%s\\n' '${{esc_env}}' > '{out_file}'\n"
        "PAYLOAD\n"
    )
    assert _BASH_BIN is not None
    result = subprocess.run(
        [_BASH_BIN, "-c", script],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert result.returncode == 0, (
        f"the heredoc round trip must succeed; stderr={result.stderr[:400]!r}"
    )
    assert out_file.read_text(encoding="utf-8") == raw, (
        "the value must survive escape, heredoc expansion and the inner sh "
        "byte-for-byte"
    )


# ---------------------------------------------------------------------------
# push-secrets.sh: the ssh branch, statically.
# ---------------------------------------------------------------------------


def test_push_secrets_ssh_branch_resolves_first_and_delivers_over_stdin() -> None:
    text = _push_secrets_text()
    resolve_at = text.index("rd_resolve_instance")
    branch_at = text.index('if [ "${KIND:-}" = "ssh" ]')
    assert resolve_at < branch_at, "the resolver runs before the ssh delivery"

    selection = _sh_function_body("rd_deliver_config_payload_to_container", text)
    delivery = _sh_function_body("rd_deliver_config_payload_into", text)
    assert "label=devcontainer.project=${PROJECT_NAME}" in selection, (
        "the containers are found by the project label, the same way container.sh "
        "finds them"
    )
    assert 'rd_engine_docker ps -aq "${filters[@]}"' in selection
    assert "rd_engine_docker exec -i" in delivery and "cat >" in delivery, (
        "values ride stdin, never a docker exec's argv"
    )
    helper = _sh_function_body("rd_engine_docker", text)
    assert 'docker --context "$REMOTE_DOCKER_CONTEXT" "$@"' in helper, (
        "the delivery's docker calls name the engine the resolver printed"
    )
    assert not re.search(r"(?<!\w)docker\s+(ps|exec)\b", selection + delivery), (
        "no delivery call may bypass the pinned helper"
    )
    assert '< "${RD_PAYLOAD_DIR}/shell.env"' in delivery, (
        "shell.env is redirected from the rendered payload"
    )
    assert "[ -s " in delivery, "the delivery verifies the file landed non-empty"
    assert "${CONTAINER_WORKSPACES_ROOT}/${PROJECT_NAME}" in selection, (
        "the workspace path is the shared derivation, not a re-derived one"
    )
    assert ': "${CONTAINER_USER:=vscode}"' in text, (
        "the delivery execs as CONTAINER_USER under set -u, so the default must "
        "be assigned in this script and not only in container.sh"
    )
    assert '"/devcontainer/${PROJECT_NAME}"' not in text, (
        "no Parameter Store prefix is derived from PROJECT_NAME (the standing pin)"
    )


def test_push_secrets_ssh_branch_never_touches_parameter_store() -> None:
    text = _push_secrets_text()
    branch_at = text.index('if [ "${KIND:-}" = "ssh" ]')
    branch_end = text.index("\nfi\n", branch_at)
    branch = text[branch_at:branch_end]
    selection = _sh_function_body("rd_deliver_config_payload_to_container", text)
    delivery = _sh_function_body("rd_deliver_config_payload_into", text)
    for scoped in (branch, selection, delivery):
        assert "put-parameter" not in scoped
        assert "rd_aws" not in scoped
        assert "rd_check_aws_auth" not in scoped

    # The EC2 publish is gone with its store: the script carries no Parameter
    # Store prefix anywhere, and the kind that has none of the three channels
    # is refused, because its container is seeded at build time and there is
    # nothing to publish to. The refusal sits between the resolution and the
    # branches, keyed on the resolved kind, so a refused run is told the seed
    # remedy before the remote requirements demand the settings of a store
    # the kind does not have.
    def _code(region: str) -> str:
        return "\n".join(
            line for line in region.splitlines() if not line.strip().startswith("#")
        )

    assert hits_in(text) == [], (
        "push-secrets.sh names no interface the profile build superseded: no "
        "Parameter Store prefix is read anywhere in the script, the EC2 publish "
        "that read one being removed with its store (the list is "
        "tests/data/superseded-references.txt)"
    )
    assert "put-parameter" not in _code(text), (
        "the EC2 publish is removed, so no arm of this script puts a parameter"
    )
    resolve_at = text.index("rd_resolve_instance")
    case_at = text.index('case "$(rd_engine_kind)" in')
    refusal_at = text.index("engine has no store to publish secrets to")
    assert resolve_at < case_at < refusal_at < branch_at, (
        "the seeded kinds' refusal sits between the resolution and the branches "
        "that deliver or publish"
    )
    refusal_case = text[case_at : text.index(";;", case_at)]
    assert "ec2 | azure)" in refusal_case, (
        "one refusal serves both kinds whose container the build seeds"
    )
    assert branch_at < text.index('if [ "${KIND:-}" = "gcp" ]'), (
        "the gcp branch follows the ssh branch"
    )
    assert 'if [ "${KIND:-}" = "azure" ]' not in text, (
        "no azure branch remains: the kind is refused before the branches run"
    )
    assert "rebuild" in text[refusal_at:branch_at], (
        "the refusal names the rebuild that reseeds the container"
    )


def test_config_payload_is_sourced_by_both_consumers() -> None:
    container = _container_text()
    push = _push_secrets_text()
    for name, text, render in (
        ("container.sh", container, "write_shell_env_payload"),
        ("push-secrets.sh", push, "write_shell_env_payload"),
    ):
        assert "config-payload.sh" in text, f"{name} must source the shared transform"
        assert render in text, f"{name} must render through {render}"


# ---------------------------------------------------------------------------
# push-secrets.sh: the ssh delivery, behaviorally.
#
# The static pins above describe the delivery without ever running it, which
# is exactly how a reference to a variable the script never assigned
# ($CONTAINER_USER, defaulted only in container.sh) survived: under set -u
# the first exec died, and the run delivered nothing. These tests run
# push-secrets.sh end to end against the stand-in resolver, a docker stub
# that records every argv and captures `exec -i`'s stdin, and real fixture
# sources -- then assert the payloads themselves reached the container paths,
# not merely that the exit status said so.
# ---------------------------------------------------------------------------


# The delivery run's project is the one the project pins, never what the environment
# says: the run is given another name in PROJECT_NAME and must ignore it.
_DELIVERY_PROJECT = repo.PROJECT_NAME
_ENVIRONMENT_PROJECT = "named-by-the-environment"

_DELIVERY_WORKSPACE = f"/workspaces/{_DELIVERY_PROJECT}"


def _delivery_container_id() -> str:
    return uuid.uuid4().hex * 2


def _fake_docker_bin(bin_dir: Path) -> None:
    """The docker stub the delivery runs answer to.

    Appends one line of joined argv per call to $FAKE_DOCKER_LOG (the whole
    argv, a leading `--context <name>` included, which it then drops to find
    the verb), captures the stdin of each `exec -i` call into
    $FAKE_DOCKER_CAPTURE_DIR/stdin-exec-<n> (n counts exec calls), answers
    `ps` with $FAKE_DOCKER_CONTAINER_ID, and succeeds at everything,
    refusing nothing.
    """
    fake = bin_dir / "docker"
    fake.write_text(
        "#!/bin/sh\n"
        "# Test stub: record argv, capture exec stdin, refuse nothing.\n"
        "set -u\n"
        'printf \'%s\\n\' "$*" >> "$FAKE_DOCKER_LOG"\n'
        '[ "$1" != --context ] || shift 2\n'
        'if [ "$1" = context ]; then\n'
        "  printf '%s\\n' \"${FAKE_DOCKER_CONTEXT:-stub-context}\"\n"
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = exec ]; then\n'
        '  n="$(grep -c -E \'^(--context [^ ]+ )?exec \' "$FAKE_DOCKER_LOG")"\n'
        '  for arg in "$@"; do\n'
        '    if [ "$arg" = -i ]; then\n'
        '      cat > "${FAKE_DOCKER_CAPTURE_DIR}/stdin-exec-${n}"\n'
        "      break\n"
        "    fi\n"
        "  done\n"
        "fi\n"
        'if [ "$1" = ps ]; then\n'
        "  printf '%s\\n' \"$FAKE_DOCKER_CONTAINER_ID\"\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    fake.chmod(0o755)


# Every variable the delivery run must default or resolve on its own: the
# assertions have to be able to tell the script's own defaults (and the
# stand-in resolver's block) from whatever this machine's environment leaks.
_DELIVERY_RUN_UNSET = (
    "CONTAINER_USER",
    "CONTAINER_WORKSPACES_ROOT",
    "PROFILE",
    "PROJECT_NAME",
    "SHELL_ENV_SOURCE",
    "REPO_SHELL_ENV",
    "INSTANCE",
    "ENGINE",
    "KIND",
    "REMOTE_DOCKER_CONTEXT",
    "REMOTE_INSTANCE_ID",
    "RD_INSTANCE_RESOLVED",
    "ENGINE_HOST",
    "ENGINE_PORT",
    "ENGINE_USER",
    "ENGINE_DOCKER_ADDR",
    "ENGINE_ENDPOINT",
)


def _run_push_secrets(
    tmp_path: Path, bin_dir: Path, extra_env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess[str], list[str], Path]:
    """push-secrets.sh end to end: stand-in resolver, docker stub, real fixtures.

    The resolver answers `_resolver_block`'s ssh block; the fixture sources
    `_write_fixture_source` wrote is wired in through SHELL_ENV_SOURCE and,
    so `rd_load_config`'s optional read of the repository's own shell.env
    cannot leak machine values into the run, REPO_SHELL_ENV; the environment
    is stripped of every variable the run must default or resolve itself.
    Returns the completed run, the stub's argv log split into lines, and the
    stdin capture directory.
    """
    _fake_docker_bin(bin_dir)
    log = tmp_path / "docker-calls.log"
    capture = tmp_path / "captured"
    capture.mkdir(exist_ok=True)
    env = dict(os.environ)
    for var in _DELIVERY_RUN_UNSET:
        env.pop(var, None)
    env.update(
        PATH=f"{bin_dir}:{env.get('PATH', '')}",
        PROJECT_NAME=_ENVIRONMENT_PROJECT,
        SHELL_ENV_SOURCE=str(tmp_path / "shell.env"),
        REPO_SHELL_ENV=str(tmp_path / "shell.env"),
        FAKE_DOCKER_LOG=str(log),
        FAKE_DOCKER_CAPTURE_DIR=str(capture),
        FAKE_DOCKER_CONTAINER_ID=_delivery_container_id(),
    )
    env.update(extra_env or {})
    assert _BASH_BIN is not None
    result = subprocess.run(
        [_BASH_BIN, str(_PUSH_SECRETS_SH)],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )
    return result, log.read_text(encoding="utf-8").splitlines(), capture


def _delivery_setup(tmp_path: Path) -> Path:
    """Fixture sources plus the stand-in resolver; returns the stub bin dir."""
    _write_fixture_source(tmp_path)
    return Path(_fake_resolver_bin(tmp_path, _resolver_block(tmp_path, kind="ssh")))


def test_push_secrets_ssh_delivery_reaches_the_running_container(
    tmp_path: Path,
) -> None:
    """The run that would have caught the unbound CONTAINER_USER: the ssh
    delivery exits 0 and the payload file lands in the running container.

    With the stand-in resolver exporting KIND=ssh and the docker stub
    refusing nothing, push-secrets.sh must exec as the default container
    user (vscode), write the file at the shared workspace derivation
    through `cat >`, and reach its own success line. The captured stdin
    proves the rendered transform -- not just an exit status -- reached the
    container: HOST_PROXY forced off, BASH_ENV repointed at the delivered
    copy, the noise stripped, pass-through lines intact.
    """
    bin_dir = _delivery_setup(tmp_path)
    result, calls, capture = _run_push_secrets(tmp_path, bin_dir)

    assert result.returncode == 0, (
        f"the delivery must succeed end to end; stderr={result.stderr[:400]!r}"
    )
    assert "Configuration delivered to every selected running" in result.stdout, (
        f"the run must reach its own success line; stdout={result.stdout[-400:]!r}"
    )

    exec_calls = [call for call in calls if " exec " in call]
    assert len(exec_calls) == 2, f"one stdin write and one verify expected; got {calls}"
    for call in exec_calls:
        assert "-u vscode" in call, (
            "the default container user must be defined in this script and used; got "
            f"{call!r}"
        )
    assert f"cat > '{_DELIVERY_WORKSPACE}/shell.env'" in exec_calls[0]
    assert "[ -s " in exec_calls[1], "the delivery verifies the file landed non-empty"

    delivered_env = (capture / "stdin-exec-1").read_text(encoding="utf-8")
    assert "export HOST_PROXY='false'" in delivered_env, (
        "the transform must reach the container, not only the payload dir"
    )
    assert f"export BASH_ENV='{_DELIVERY_WORKSPACE}/shell.env'" in delivered_env, (
        "BASH_ENV must be repointed at the copy the container just received"
    )
    assert "HTTP_PROXY" not in delivered_env and "#" not in delivered_env, (
        "the container receives the stripped remote flavor"
    )
    assert "export LOCAL_DOCKER_CONTEXT='orbstack'" in delivered_env, (
        "unrelated lines pass through"
    )


def test_push_secrets_ssh_delivery_honors_a_pinned_user(tmp_path: Path) -> None:
    """A caller-pinned CONTAINER_USER wins over the default.

    The run rides `-u deployer` from the caller's environment into every exec,
    the `:=` default may only fill an unset variable, never clobber a pinned
    one.
    """
    bin_dir = _delivery_setup(tmp_path)
    result, calls, capture = _run_push_secrets(
        tmp_path,
        bin_dir,
        extra_env={"CONTAINER_USER": "deployer"},
    )

    assert result.returncode == 0, f"stderr={result.stderr[:400]!r}"
    exec_calls = [call for call in calls if " exec " in call]
    assert len(exec_calls) == 2, f"one stdin write and one verify expected; got {calls}"
    for call in exec_calls:
        assert "-u deployer" in call, (
            f"the pinned user must reach every exec; got {call!r}"
        )
    assert f"cat > '{_DELIVERY_WORKSPACE}/shell.env'" in exec_calls[0]
    assert (
        (capture / "stdin-exec-1")
        .read_text(encoding="utf-8")
        .startswith("export HOST_PROXY='false'")
    )


def test_push_secrets_ssh_delivery_addresses_the_resolved_engine_on_every_call(
    tmp_path: Path,
) -> None:
    """Every docker call of the ssh delivery names the engine this run resolved.

    `make connect-start` leaves the machine's active docker context alone and
    `make push-secrets` selects no profile, so nothing else pins an engine for
    the delivery: a plain `docker ps` or `docker exec` would reach whatever
    context is active, and a local container that carries the project label
    would be given the engine's shell.env while the run reported success. The
    stub answers every call and records its whole argv, so the assertion reads
    what each call addressed.
    """
    bin_dir = _delivery_setup(tmp_path)
    result, calls, _capture = _run_push_secrets(
        tmp_path, bin_dir, extra_env={"FAKE_DOCKER_CONTEXT": "the-active-context"}
    )

    assert result.returncode == 0, f"stderr={result.stderr[:400]!r}"
    assert calls, "the delivery must have reached docker for this to prove anything"
    for call in calls:
        assert call.startswith(f"--context {_RESOLVER_CONTEXT} "), (
            "the call must name the engine the resolver printed, ahead of the "
            f"machine's active context; got {call!r}"
        )
    verbs = {call.split()[2] for call in calls}
    assert {"ps", "exec"} <= verbs, f"the ps and both execs are pinned; got {calls}"


def test_clean_takes_the_no_container_branch_on_an_ssh_engine(tmp_path: Path) -> None:
    """`clean` against an ssh engine holding no project container removes nothing.

    The branch a CI runner's engine always takes: the docker stub answers no
    project container ids and no orphaned workspace volume, so the run must
    report nothing to remove and exit 0 -- never reaching a container guard
    or a volume removal.
    """
    bin_dir = Path(_fake_resolver_bin(tmp_path, _resolver_block(tmp_path, kind="ssh")))
    docker_stub = bin_dir / "docker"
    docker_stub.write_text(
        "#!/bin/sh\n"
        "# Test stub: the clean path's docker surface, nothing more.\n"
        "set -u\n"
        'printf \'%s\\n\' "$*" >> "$FAKE_DOCKER_LOG"\n'
        'if [ "$1" = context ]; then\n'
        "  printf '%s\\n' \"${FAKE_DOCKER_CONTEXT:-stub-context}\"\n"
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = ps ]; then\n'
        "  exit 0\n"
        "fi\n"
        'if [ "$1" = volume ]; then\n'
        "  # inspect: the orphaned volume does not exist; rm: never reached\n"
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    docker_stub.chmod(0o755)
    log = tmp_path / "docker-calls.log"

    script = (
        "set -euo pipefail\n"
        f'export FAKE_DOCKER_CONTEXT="{_RESOLVER_CONTEXT}"\n'
        f'export FAKE_DOCKER_LOG="{log}"\n'
        'export INSTANCE="fake-inst"\n'
        'export PROFILE="clean-profile"\n'
        # The selection `make` exports for one profile: every volume name the script
        # reads, handed as make hands them, since a name this script derives itself
        # could disagree with the one the override mounted.
        f'export WORKSPACE_VOLUME="{repo.workspace_volume("clean-profile")}"\n'
        f'export CLAUDE_VOLUME="{repo.claude_volume("clean-profile")}"\n'
        f'export VSCODE_SERVER_VOLUME="{repo.vscode_server_volume("clean-profile")}"\n'
        "export VSCODE_EXTENSIONS_VOLUME="
        f'"{repo.vscode_extensions_volume("clean-profile")}"\n'
        f'export REPO_SHELL_ENV="{tmp_path / "no-shell-env"}"\n'
        f'"{_CONTAINER_SH}" clean\n'
    )
    assert _BASH_BIN is not None
    env = dict(os.environ)
    for var in (
        "ENGINE",
        "KIND",
        "REMOTE_DOCKER_CONTEXT",
        "REMOTE_INSTANCE_ID",
        "RD_INSTANCE_RESOLVED",
        "ENGINE_HOST",
        "ENGINE_PORT",
        "ENGINE_USER",
        "ENGINE_DOCKER_ADDR",
        "ENGINE_ENDPOINT",
        "LOCAL_DOCKER_CONTEXT",
        "PROJECT_NAME",
    ):
        env.pop(var, None)
    env.update(
        PATH=f"{bin_dir}:{env.get('PATH', '')}",
        PROJECT_NAME="clean-proj",
    )
    result = subprocess.run(
        [_BASH_BIN, "-c", script],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )

    assert result.returncode == 0, (
        f"the no-container clean must succeed; stdout={result.stdout[-400:]!r} "
        f"stderr={result.stderr[-400:]!r}"
    )
    assert "nothing left to remove" in result.stdout
    calls = log.read_text(encoding="utf-8").splitlines()
    assert any(
        "ps -aq" in call
        and f"devcontainer.project={repo.PROJECT_NAME}" in call
        and "devcontainer.profile=clean-profile" in call
        for call in calls
    ), f"the profile's container lookup must run through the stub; calls={calls!r}"
    assert any(
        call.startswith("volume inspect")
        and repo.workspace_volume("clean-profile") in call
        for call in calls
    ), f"the profile's own workspace volume is the one looked for; calls={calls!r}"
    assert any(
        call.startswith("volume inspect")
        and repo.claude_volume("clean-profile") in call
        for call in calls
    ), f"a clean also looks for the profile's Claude state volume; calls={calls!r}"
    assert not any("volume rm" in call for call in calls), (
        f"nothing may be removed when no container exists; calls={calls!r}"
    )
