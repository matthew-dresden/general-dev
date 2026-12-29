"""The azure engine kind's shell surface: the seed that retired its store, and the
TLS path the retirement must not touch.

The Python half of the TLS surface (`certs.py`'s Key Vault client, the
kind-selected publication, `transport_azure.install-material`) carries its own
coverage in `tests/test_certs.py` and `tests/test_transport_azure.py`. This file
pins the SHELL half, the same static-text approach
`tests/test_engine_container_path.py` and `tests/test_container_verify.py` take
for the other kinds' branches, plus one behavioral run of `push-secrets.sh`
against an azure instance. The behavioral build pins (a build on a stubbed azure
engine seeds the transformed payload and requires `shell.env`) live beside the
ssh and ec2 ones they generalize, in `tests/test_profile_build_remote.py`.

The invariants under test, per entry point:

- `certs.sh` refuses ssh engines once, after resolution, with the same message it
  has always carried; azure keeps all four TLS subcommands: publish runs with no
  region, no profile and no AWS session (the az CLI is ambiently logged in), and
  install reaches the azure transport with the daemon user alone; the ec2 arms
  keep their byte-identical lines. No arm of the certs dispatcher names the
  `shell-env` secret: the TLS material is the only thing the vault holds for the
  daemon now.
- `push-secrets.sh` refuses an azure instance beside the EC2 one, from the
  resolved kind, before any remote requirement: an azure engine has no store to
  publish to (its container is seeded at build time), the refusal names the
  rebuild that reseeds the container, and no az call and no legacy-entry removal
  runs. The ssh branch still exits first and the gcp branch still publishes to
  Secret Manager and removes the legacy entry.
- `container.sh` assigns the gcp trio alone in the dispatch prelude, hands no
  azure value to the override command, seeds the azure engine's payload like the
  ssh and ec2 ones, and the staleness probe has no azure arm: an azure build
  returns from the seeded branch before any store is probed.
- `postcreate-wrapper.sh` has no azure bootstrap at all: a container of a kind
  whose build seeds the file fails fast naming the rebuild, and only the gcp kind
  bootstraps from a store.
- the TLS surface is untouched: the certs dispatcher's azure arms, the record's
  vault key and its accessor, the publication client's publishable set, the
  status probe and the platform unit's role grants are exactly what release 6.0.0
  shipped.
- `make help`, the lifecycle skill and the docs name azure among the kinds the
  build seeds, and the one store kind that keeps a credential-dependent refresh
  step is gcp.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from build_support import bundle_features, static_features
from conftest import _function_body
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.profile.bundles import DEFAULT_BUNDLES
from markdown_blocks import collapse
from superseded_terms import COMMAND, hits_in, terms_of

_REPO_ROOT = Path(__file__).resolve().parent.parent
_RD_DIR = _REPO_ROOT / ".devcontainer" / "remote-docker"
_CERTS_SH = _RD_DIR / "certs.sh"
_PUSH_SECRETS_SH = _RD_DIR / "push-secrets.sh"
_CONTAINER_SH = _RD_DIR / "container.sh"
_POSTCREATE_SH = _REPO_ROOT / ".devcontainer" / "postcreate-wrapper.sh"
_MAKEFILE = _REPO_ROOT / "Makefile"
_LIFECYCLE_SKILL = (
    _REPO_ROOT / ".agents" / "skills" / "gd-container-lifecycle" / "SKILL.md"
)

_TIMEOUT_ENV_VAR = "AZURE_SECRETS_PATH_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_BASH_BIN = shutil.which("bash")
_RESOLVER_CONTEXT = "resolver-context-must-not-win"
_DELIVERY_PROJECT = "general-dev"
_DELIVERY_INSTANCE = "fake-inst"


def _certs_text() -> str:
    return _CERTS_SH.read_text(encoding="utf-8")


def _push_secrets_text() -> str:
    return _PUSH_SECRETS_SH.read_text(encoding="utf-8")


def _container_text() -> str:
    return _CONTAINER_SH.read_text(encoding="utf-8")


def _postcreate_text() -> str:
    return _POSTCREATE_SH.read_text(encoding="utf-8")


def _sh_function_body(name: str, text: str) -> str:
    return _function_body(name, text=text)


# ---------------------------------------------------------------------------
# certs.sh: the kind-aware dispatcher, TLS only.
# ---------------------------------------------------------------------------


def test_certs_sh_refuses_ssh_once_after_resolution_and_allows_azure() -> None:
    text = _certs_text()
    resolve_at = text.index("rd_resolve_instance")
    guard_at = text.index('if [ "$(rd_engine_kind)" = "ssh" ]; then')
    assert resolve_at < guard_at, (
        "the ssh refusal must sit after resolution, so the diagnosis names a "
        "resolved instance rather than a guess"
    )
    assert "no TLS material exists for ssh engines" in text, (
        "the refusal message is load-bearing"
    )
    assert 'rd_require_engine_kind ec2 "no TLS material' not in text, (
        "the guard must refuse ssh alone; an azure engine keeps all four subcommands"
    )
    assert 'rd_engine_kind)" = "azure"' in text, "the azure kinds must branch somewhere"


def test_certs_sh_azure_publish_runs_without_any_aws_session() -> None:
    text = _certs_text()
    publish_arm = text[text.index("  publish)") : text.index("  *)")]
    assert publish_arm.count('rd_engine_kind)" = "azure"') == 1
    azure_arm, ec2_arm = publish_arm.split("else", 1)
    assert "rd_require_cmd az" in azure_arm
    assert "run_certs publish" in azure_arm
    assert "--region" not in azure_arm, (
        "the az CLI is ambiently logged in; no region rides the call"
    )
    assert "AWS_PROFILE" not in azure_arm, "no profile rides an azure publish"
    assert "rd_require_aws_config" not in azure_arm
    assert "rd_check_aws_auth" not in azure_arm
    # The arm's call is one bare line: the kind-dispatched module owns every
    # argument, so a flag added beside the call would be a second writer of
    # the vault surface. The slice stops at the gcp arm, whose own bare call
    # must not stand in for the azure one.
    azure_only = azure_arm[: azure_arm.index('elif [ "$(rd_engine_kind)" = "gcp" ]')]
    assert "run_certs publish" in [line.strip() for line in azure_only.splitlines()], (
        "the azure publish arm's call is exactly the bare module dispatch"
    )
    # The ec2 arm keeps its exact shape.
    assert (
        'AWS_PROFILE="$REMOTE_AWS_PROFILE" run_certs publish --region '
        '"$REMOTE_AWS_REGION"' in ec2_arm
    )
    assert "rd_check_aws_auth" in ec2_arm


def test_certs_sh_azure_install_reaches_the_azure_transport() -> None:
    text = _certs_text()
    install_arm = text[text.index("  install)") : text.index("  publish)")]
    assert install_arm.count('rd_engine_kind)" = "azure"') == 1
    azure_arm, ec2_arm = install_arm.split("else", 1)
    assert "rd_require_cmd az" in azure_arm
    assert "devcontainer_config.transport_azure install-material" in azure_arm
    assert '--instance "$INSTANCE"' in azure_arm
    assert '--daemon-user "$REMOTE_DAEMON_USER"' in azure_arm
    assert "--instance-id" not in azure_arm, "an azure engine has no EC2 id to name"
    assert "--profile" not in azure_arm and "--region" not in azure_arm
    # The arm's call, read across its continuations and through the one
    # collapse `markdown_blocks` defines, is byte for byte what release 6.0.0
    # shipped: the transport owns every flag, so a flag added beside the call
    # would be a second writer of the TLS surface. The slice runs from the
    # call's first token to the arm's next statement, and the assert is
    # equality, not containment: a flag appended after the last one must
    # fail the pin.
    flattened = collapse(azure_arm.replace("\\\n", " "))
    call = flattened[flattened.index("PYTHONPATH=") : flattened.index(" rd_ok ")]
    assert call == (
        'PYTHONPATH="$RD_PYTHONPATH" python3 '
        "-m devcontainer_config.transport_azure install-material "
        '--instance "$INSTANCE" --daemon-user "$REMOTE_DAEMON_USER"'
    ), "the azure install arm's call is exactly the bare transport dispatch"
    # The ec2 arm keeps its exact shape.
    assert "devcontainer_config.transport install-material" in ec2_arm
    assert '--instance-id "$REMOTE_INSTANCE_ID"' in ec2_arm
    assert '--profile "$REMOTE_AWS_PROFILE"' in ec2_arm
    assert '--region "$REMOTE_AWS_REGION"' in ec2_arm


def test_the_certs_dispatcher_never_names_the_shell_env_secret() -> None:
    """The vault holds the daemon's TLS material and nothing else now.

    The store's `shell-env` entry and every reader of it are retired; the certs
    dispatcher's azure arms address the published TLS names alone, so a store
    word inside a certs arm would be a reader the retirement left behind.
    """
    text = _certs_text()
    assert hits_in(text) == [], (
        "certs.sh names no interface the profile build superseded (the list is "
        "tests/data/superseded-references.txt)"
    )
    for arm_name, start, end in (
        ("publish", text.index("  publish)"), text.index("  *)")),
        ("install", text.index("  install)"), text.index("  publish)")),
    ):
        arm = text[start:end]
        assert "shell-env" not in arm, (
            f"the certs {arm_name} arm must address the TLS material alone, not "
            "the retired store entry"
        )


# ---------------------------------------------------------------------------
# push-secrets.sh: the azure refusal.
# ---------------------------------------------------------------------------


def test_push_secrets_refuses_an_azure_instance_beside_the_ec2_one() -> None:
    """The seeded kinds are refused from the resolved kind, before any requirement.

    An azure engine's container is seeded the transformed shell.env at build
    time, fresh on every rebuild, so there is no store to publish to and nothing
    to refresh. The refusal is the EC2 refusal's, keyed on both seeded kinds at
    one place, and no azure branch and no Key Vault write remains anywhere in
    the script.
    """
    text = _push_secrets_text()
    resolve_at = text.index("rd_resolve_instance\n")
    remote_at = text.index("rd_require_remote_config")
    refusal_at = text.index('case "$(rd_engine_kind)" in')
    assert resolve_at < refusal_at < remote_at, (
        "the refusal is decided from the resolved kind before the remote "
        "requirements, whose settings would serve a store no seeded kind has"
    )
    refusal = text[refusal_at : text.index(";;", refusal_at)]
    assert "ec2 | azure)" in refusal, (
        "one refusal serves both kinds whose container the build seeds"
    )
    assert "no store" in refusal, "the refusal says why: there is no store"
    assert "rebuild" in refusal, (
        "the refusal names the rebuild that reseeds the container"
    )
    assert "az login" not in refusal, (
        "no store is reached, so there is nothing to sign in to"
    )
    assert "az keyvault" not in text, (
        "no Key Vault write remains in the script; the vault's writer is the "
        "certs publication client"
    )
    assert 'if [ "${KIND:-}" = "azure" ]' not in text, (
        "no azure branch remains: the kind is refused before the branches run"
    )
    assert 'if [ "${KIND:-}" = "ssh" ]' in text, "the ssh delivery keeps its branch"
    assert 'if [ "${KIND:-}" = "gcp" ]' in text, "the gcp publish keeps its branch"
    assert hits_in(text) == [], (
        "push-secrets.sh names no interface the profile build superseded (the "
        "list is tests/data/superseded-references.txt)"
    )


def test_the_gcp_branch_keeps_its_publish_and_the_legacy_removal() -> None:
    """The one store kind that keeps a shell.env publish keeps its removal too.

    The legacy entry an earlier release published is removed after the gcp
    publish, as before; an existing azure instance's entry is issue #84's
    work, reachable through the removal command directly.
    """
    text = _push_secrets_text()
    gcp_branch_at = text.index('if [ "${KIND:-}" = "gcp" ]')
    gcp_branch = text[gcp_branch_at:]
    assert "rd_publish_config_payload_to_secret_manager" in gcp_branch
    assert "rd_remove_legacy_store_entry" in gcp_branch
    assert '"${prefix}-shell-env"' in text, "the gcp secret keeps its name"
    removal = _sh_function_body("rd_remove_legacy_store_entry", text)
    assert "instance-legacy-remove" in removal


# ---------------------------------------------------------------------------
# push-secrets.sh behavioral: the azure refusal run for real.
# ---------------------------------------------------------------------------


def _fake_resolver_bin(tmp_path: Path) -> str:
    """A PATH directory whose python3 answers resolve-instance with an azure block.

    The block is the resolver's azure answer, the one lib.sh's export loop
    consumes. No other cli call is answered: a run that reached the removed
    accessor would fail on its own, and the run under test must be refused
    before any call beyond the resolution.
    """
    real_python = shutil.which("python3")
    assert real_python is not None, "python3 must be installed to run this suite"
    certs_dir = tmp_path / "certs"
    certs_dir.mkdir(exist_ok=True)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "python3"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]'
        ' && [ "$3" = "resolve-instance" ]; then\n'
        f"  printf 'INSTANCE={_DELIVERY_INSTANCE}\\nKIND=azure\\n"
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\\nCERTS_DIR={certs_dir}\\n'\n"
        "  exit 0\n"
        "fi\n"
        f'exec "{real_python}" "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(bin_dir)


def _recording_az_bin(tmp_path: Path, log: Path) -> str:
    """A PATH directory whose az records every argv and succeeds."""
    bin_dir = tmp_path / "az-bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "az"
    fake.write_text(
        f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> "{log}"\nexit 0\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(bin_dir)


_FIXTURE_ENV_TEXT = (
    "# a leading comment\n"
    "\n"
    "export HOST_PROXY='true'\n"
    "export HOST_PROXY_URL='http://proxy.example.com:8080'\n"
    "export HTTP_PROXY='http://proxy.example.com:8080'\n"
    "export BASH_ENV='/local/path/shell.env'\n"
    "export LOCAL_DOCKER_CONTEXT='orbstack'\n"
    "export REMOTE_AWS_REGION='us-east-1'\n"
)


def test_push_secrets_refuses_an_azure_instance_before_any_call(tmp_path: Path) -> None:
    """The azure run stops at its refusal, with no store call and no removal.

    With the stand-in resolver exporting KIND=azure and an az stub recording
    every argv, the run must be refused naming the seed and the rebuild, and
    the az log must stay empty: nothing is published, and the legacy-entry
    removal of a store the kind does not have never runs.
    """
    (tmp_path / "shell.env").write_text(_FIXTURE_ENV_TEXT, encoding="utf-8")
    az_log = tmp_path / "az-calls.log"
    az_log.write_text("", encoding="utf-8")
    bin_dir = Path(_fake_resolver_bin(tmp_path))
    az_bin = Path(_recording_az_bin(tmp_path, az_log))

    env = dict(os.environ)
    env.update(
        PATH=f"{bin_dir}:{az_bin}:{env.get('PATH', '')}",
        PROJECT_NAME=_DELIVERY_PROJECT,
        SHELL_ENV_SOURCE=str(tmp_path / "shell.env"),
        REPO_SHELL_ENV=str(tmp_path / "shell.env"),
        CONTAINER_WORKSPACES_ROOT="/workspaces",
    )
    for var in (
        "INSTANCE",
        "KIND",
        "ENGINE",
        "REMOTE_INSTANCE_ID",
        "REMOTE_AWS_PROFILE",
        "REMOTE_AWS_REGION",
    ):
        env.pop(var, None)
    assert _BASH_BIN is not None
    result = subprocess.run(
        [_BASH_BIN, str(_PUSH_SECRETS_SH)],
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        env=env,
    )

    assert result.returncode != 0, (
        f"an azure instance is refused; stdout={result.stdout[-400:]!r}"
    )
    assert "no store" in result.stderr, (
        f"the refusal says why: an azure engine has no store; "
        f"stderr={result.stderr[-400:]!r}"
    )
    assert "rebuild" in result.stderr, (
        f"the refusal names the rebuild that reseeds the container; "
        f"stderr={result.stderr[-400:]!r}"
    )
    assert az_log.read_text(encoding="utf-8") == "", (
        f"no az call may run for a refused instance: {az_log.read_text()!r}"
    )


# ---------------------------------------------------------------------------
# container.sh: the prelude, the build override, the seed, the staleness probe.
# ---------------------------------------------------------------------------


def test_container_prelude_assigns_only_the_gcp_trio() -> None:
    """The dispatch prelude carries no azure pair and no store prefix.

    The vault name's readers were the removed publish, the removed staleness
    probe and the removed container environment entry, so the prelude assigns
    only what the gcp container's postCreate bootstrap reads: the gcp trio,
    from the engine address record the deploy wrote.
    """
    text = _container_text()
    prelude_at = text.index("if rd_resolve_instance_quiet; then")
    end_at = text.index("\n  fi\n", prelude_at) + len("\n  fi\n")
    prelude = text[prelude_at:end_at]
    assert "azure" not in prelude, (
        "no arm of the prelude is keyed on azure: the kind needs no store "
        "addressing, because its container is seeded at build time"
    )
    assert hits_in(prelude) == [], (
        "the prelude names no interface the profile build superseded (the list "
        "is tests/data/superseded-references.txt)"
    )
    assert hits_in(text) == [], (
        "container.sh names no interface the profile build superseded anywhere "
        "in it (the list is tests/data/superseded-references.txt)"
    )
    gcp_arm_at = prelude.index('[ "$(rd_engine_kind)" = "gcp" ]')
    gcp_arm = prelude[gcp_arm_at:]
    assert "DEVCONTAINER_ENGINE_KIND=gcp" in gcp_arm
    assert "gcp-project-id" in gcp_arm and "gcp-secrets-prefix" in gcp_arm, (
        "the gcp trio comes from the engine address record's one reader"
    )


def test_container_build_override_hands_the_gcp_trio_alone() -> None:
    """The resolved kind picks what the override command is told; no azure value.

    What the gcp patch contains is `tests/test_override_config.py`'s case. Here
    the build is pinned to carry no vault name for any kind: the azure case is
    gone, and the one case left is gcp's.
    """
    body = _sh_function_body("rdc_write_override_config", _container_text())
    assert "azure" not in body, (
        "no case of the build override is keyed on azure: the override carries "
        "no store address for an azure engine's container"
    )
    gcp_arm = body[body.index("gcp)") : body.index("esac")]
    assert '"DEVCONTAINER_GCP_PROJECT=${DEVCONTAINER_GCP_PROJECT:-}"' in gcp_arm
    assert '"DEVCONTAINER_SECRETS_PREFIX=${DEVCONTAINER_SECRETS_PREFIX:-}"' in gcp_arm
    assert '"ENGINE_KIND=${kind}"' in body
    assert "profile-override" in body, "the patch is made by the one override command"
    assert "jq" not in body, (
        "there is no second generator of the override beside the command"
    )


def test_the_seed_and_the_prerequisites_carry_no_azure_branch() -> None:
    """An azure build runs the seed an ssh and an ec2 build run.

    The payload seed is one mechanism: the remote arm's case excuses only the
    kind whose container still bootstraps from its store (gcp), and the build
    requires `shell.env` on every engine but a remote gcp one. No branch of
    either body is keyed on azure.
    """
    container = _container_text()
    environment = _sh_function_body("rdc_seed_environment", container)
    assert "azure" not in environment, (
        "the seed path carries no azure branch: an azure build takes the same "
        "seed the ssh and ec2 builds take"
    )
    assert "gcp" in environment, (
        "the case still excuses the one kind that bootstraps from its store"
    )
    assert "rdc_seed_config_payload" in environment, (
        "the seed is the shared mechanism, not a second spelling"
    )
    prereqs = _sh_function_body("rdc_build_prereqs", container)
    assert "azure" not in prereqs, (
        "the build prerequisites carry no azure branch: an azure build requires "
        "the file it seeds"
    )
    assert "rdc_require_shell_env" in prereqs


def test_staleness_probe_has_no_azure_arm() -> None:
    """An azure build returns from the seeded branch before any store is probed.

    The early return covers the kinds whose container is seeded at build time
    (ssh, ec2 and azure), so the probe below it belongs to the gcp store alone:
    no Key Vault read, no az requirement, no vault reader of the removed
    accessor, and the shared comparison and republish unchanged behind it.
    """
    body = _sh_function_body("rdc_ensure_secrets_current", _container_text())
    require_at = body.index("rd_require_remote_config")
    case_at = body.index('case "$(rd_engine_kind)" in')
    seeded_at = body.index("ssh | ec2 | azure)")
    skip_at = body.index("SKIP_SECRETS_CHECK")
    gcp_at = body.index("rd_require_cmd gcloud")
    assert require_at < case_at < seeded_at < skip_at < gcp_at, (
        "the seeded kinds return from one branch that sits between the remote "
        "requirements and the store probe, and the skip guard behind it guards "
        "the store comparison only"
    )
    seeded_branch = body[seeded_at : body.index(";;", seeded_at)]
    assert "volume" in seeded_branch, (
        "the branch states that config seeds into the volume at build time"
    )
    assert "rebuild" in seeded_branch, (
        "the branch states the payload is fresh on every rebuild"
    )
    store_words = ("keyvault", "vault", "az keyvault", "az login", "rd_require_cmd az")
    for store_word in store_words:
        assert store_word not in body, (
            f"no arm of the probe reaches a Key Vault ({store_word!r} found): the "
            "azure arm is removed with its store"
        )
    assert all(not term.holds(body) for term in terms_of(COMMAND)), (
        "the probe names no removed subcommand: it reads no vault through the "
        "accessor the retirement deleted"
    )
    assert "describe-parameters" not in body, (
        "no arm of the case describes parameters; the store kinds probe their "
        "own stores alone"
    )
    assert 'gcloud secrets describe "${prefix}-shell-env"' in body, (
        "the gcp arm keeps its probe"
    )
    assert body.count("fromisoformat") == 1, (
        "the one python3 heredoc serves the store kinds; a second copy would drift"
    )
    assert "published >= local_mtime" in body
    assert body.count("push-secrets.sh") == 1, (
        "the one publish call is the shared tail's, reached by the store kind only"
    )
    assert "store_label" in body, (
        "the store's name in the verdict line follows the kind"
    )


# ---------------------------------------------------------------------------
# postcreate-wrapper.sh: no azure bootstrap.
# ---------------------------------------------------------------------------


def test_postcreate_has_no_azure_bootstrap() -> None:
    """The kinds whose build seeds the file fail fast; only gcp bootstraps.

    The azure arm, its token fetch and its vault fetch are gone with the store
    they read: a container of a seeded kind that finds no file is failed with
    the rebuild remedy, never sent to a vault.
    """
    text = _postcreate_text()
    assert hits_in(text) == [], (
        "postcreate-wrapper.sh names no interface the profile build superseded "
        "(the list is tests/data/superseded-references.txt)"
    )
    body = _sh_function_body("bootstrap_secrets", text)
    file_present_at = body.index('if [ -f "${SHELL_ENV}" ]')
    gcp_at = body.index('if [ "${DEVCONTAINER_ENGINE_KIND}" = "gcp" ]')
    assert file_present_at < gcp_at, "the file-present branch wins first"
    assert "azure" not in body, (
        "no arm of the bootstrap is keyed on azure: an azure container reads "
        "the copy its build seeded"
    )
    assert "bootstrap_secrets_from_secret_manager" in body, (
        "the gcp arm keeps its store bootstrap"
    )
    assert "Parameter Store" not in body and "Key Vault" not in body, (
        "no bootstrap fetches shell.env from either retired store"
    )
    failure = _sh_function_body("fail_bootstrap", text)
    assert "rebuild" in failure, (
        "the fall-through's remedy names the rebuild that seeds the file"
    )
    assert "gcp" in failure, (
        "the remedy still names the sign-in path of the one kind that "
        "bootstraps from a store"
    )


def test_postcreate_declares_the_gcp_knobs_and_no_azure_ones() -> None:
    """The wrapper declares the gcp bootstrap's knobs and nothing azure.

    The azure platform constants declared the store read no azure container
    makes any more; the gcp ones declare the read its container still makes,
    and the identity timeout they share stays. The removed azure knobs are on
    the superseded list, so the repository-wide scan pins their absence; this
    test reads that list instead of spelling any of it.
    """
    text = _postcreate_text()
    assert hits_in(text) == [], (
        "the wrapper names no interface the profile build superseded (the list "
        "is tests/data/superseded-references.txt)"
    )
    for gcp_var in (
        "DEVCONTAINER_GCP_METADATA_ENDPOINT",
        "DEVCONTAINER_GCP_METADATA_TOKEN_PATH",
        "DEVCONTAINER_SECRET_MANAGER_ENDPOINT",
        "DEVCONTAINER_GCP_METADATA_FLAVOR",
    ):
        assert gcp_var in text, f"the gcp bootstrap's own knob {gcp_var} is declared"
    assert "DEVCONTAINER_IMDS_TIMEOUT_SECONDS" in text, (
        "the connect timeout the gcp fetch bounds stays"
    )
    assert "aws ssm" not in text


# ---------------------------------------------------------------------------
# the TLS surface: untouched by the retirement.
# ---------------------------------------------------------------------------


def test_the_record_keeps_its_vault_key_for_the_tls_readers() -> None:
    """The address record's vault key and its accessor serve the TLS surface.

    The certs publication client and the status probe read the record's vault
    name; the shell surfaces that read it for the store are gone, but the key,
    its accessor and the record writer are the TLS material's addressing and
    stay exactly as release 6.0.0 shipped them.
    """
    from devcontainer_config import instances

    assert instances.VAULT_NAME_KEY == "vault_name"
    root = _REPO_ROOT
    instances_text = (
        root
        / ".claude"
        / "plugins"
        / "devcontainer"
        / "scripts"
        / "devcontainer_config"
        / "instances.py"
    ).read_text(encoding="utf-8")
    assert "def engine_vault_name(" in instances_text
    certs_text = (
        root
        / ".claude"
        / "plugins"
        / "devcontainer"
        / "scripts"
        / "devcontainer_config"
        / "certs.py"
    ).read_text(encoding="utf-8")
    assert "AZURE_PUBLISHABLE" in certs_text
    assert "class KeyVaultClient" in certs_text
    status_text = (
        root
        / ".claude"
        / "plugins"
        / "devcontainer"
        / "scripts"
        / "devcontainer_config"
        / "instance_ops.py"
    ).read_text(encoding="utf-8")
    assert "_azure_secrets_present" in status_text


def test_the_platform_unit_keeps_the_vault_and_its_four_grants() -> None:
    """The vault, its two identity roles and its two human grants stay.

    The vault holds the daemon's published TLS material, whose writer is the
    officer grant and whose reader is the identity's read-only role; the store
    that shared the vault is gone, and nothing of the platform unit's security
    posture changes with it.
    """
    text = (
        _REPO_ROOT / "provider" / "azure" / "modules" / "security" / "main.tf"
    ).read_text(encoding="utf-8")
    assert 'resource "azurerm_key_vault" "this"' in text
    assert 'role_definition_name = "Key Vault Secrets User"' in text
    assert 'role_definition_name = "Azure Relay Listener"' in text
    assert 'role_definition_name = "Azure Relay Sender"' in text
    assert 'role_definition_name = "Key Vault Secrets Officer"' in text
    assert "soft_delete_retention_days" in text
    assert "rbac_authorization_enabled" in text
    assert "shell-env" not in text, (
        "the platform unit declares no shell-env secret: the vault is "
        "provisioned for the TLS material, and the store entry had no "
        "provisioning of its own"
    )


# ---------------------------------------------------------------------------
# make help, the skill, and the docs: one way to start a container.
# ---------------------------------------------------------------------------


def test_the_help_rows_name_azure_among_the_seeded_kinds() -> None:
    """The help surface says which kinds seed and which one keeps a store.

    The deploy row names the store publish as gcp's alone and azure as seeded
    at build; the push-secrets row names EC2 and azure as the kinds with no
    store, and the deploy recipe runs the publish for gcp only.
    """
    text = _MAKEFILE.read_text(encoding="utf-8")
    assert "store publish (gcp only; others seed at build)" in text, (
        "the instance-deploy row names the one store kind and the seeded kinds"
    )
    assert "EC2 and azure have no store: the build seeds them" in text, (
        "the push-secrets row names both kinds whose container the build seeds"
    )
    assert "(Secret Manager)" in text, (
        "the push-secrets row names the one store that keeps a publish"
    )
    publish_at = text.index('make --no-print-directory push-secrets INSTANCE="$$name"')
    guard_at = text.rindex("if ", 0, publish_at)
    guard = text[guard_at:publish_at]
    assert '[ "$$kind" = "gcp" ]' in guard, (
        "the deploy recipe runs the publish behind the store kind's guard"
    )
    assert "azure" not in guard, (
        "no guard of the deploy runs the publish for a seeded kind"
    )


def test_the_lifecycle_skill_names_azure_among_the_seeded_engines() -> None:
    """The skill's engine sections carry the one path and the one store kind.

    The build-prerequisites guarantee names azure among the engines that
    require `shell.env` because they seed it, and the credential-needed step
    names gcp alone.
    """
    skill = _LIFECYCLE_SKILL.read_text(encoding="utf-8")
    assert "(local, ssh, ec2 and azure)" in skill, (
        "the prerequisites guarantee names every engine whose build seeds the file"
    )
    assert "gcp kind, whose store copy" in skill, (
        "the credential-needed step names the one kind that keeps a store copy"
    )
    assert "azure and gcp kinds, whose store copy" not in skill, (
        "no sentence of the skill still says azure keeps a store copy"
    )
    assert hits_in(skill) == [], (
        "the skill names no interface the profile build superseded (the list is "
        "tests/data/superseded-references.txt)"
    )


# ---------------------------------------------------------------------------
# the bundles: the azure CLI ships in the image beside the aws CLI.
# ---------------------------------------------------------------------------


def test_azure_cli_feature_is_azure_bundle_and_follows_the_aws_cli_feature() -> None:
    """The two bundles are files of their own, each the one place its feature is
    written, and a profile that leaves `bundles` out installs both, the azure one after
    the aws one."""
    aws = bundle_features("aws")
    azure = bundle_features("azure")
    assert len(aws) == 1 and len(azure) == 1, "each of the two CLIs is one feature"
    assert not set(azure) & set(static_features()), (
        "the core does not carry the azure CLI too"
    )

    default = [feature for name in DEFAULT_BUNDLES for feature in bundle_features(name)]
    assert {*aws, *azure} <= set(default), (
        "a profile that leaves `bundles` out installs both"
    )
    assert default.index(next(iter(aws))) < default.index(next(iter(azure))), (
        "and the azure CLI is declared after the aws one, as it was beside it in "
        "release 1.0.0"
    )
