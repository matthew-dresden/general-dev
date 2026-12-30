"""The gcp kind's secrets-and-certificates shell surface, after its store retired.

The Python half of the gcp slices (`certs.py`'s Secret Manager client, the
kind-selected publication, `transport_gcp`'s applied-checksum compare and
wait) carries its own coverage in `tests/test_certs.py` and
`tests/test_transport_gcp.py`. This file pins the SHELL half, the same
static-text approach `tests/test_azure_secrets_path.py` takes for the azure
kind's branches, plus one behavioral run of `push-secrets.sh` against a gcp
instance.

The invariants under test, per entry point:

- `certs.sh` keeps the ssh refusal once, after resolution; the gcp publish
  arm demands gcloud alone and runs the kind-dispatched module publish; and
  the gcp install arm refuses, naming the make target that owns the
  boot-applied flow, because a gcp VM has no run-command channel for this
  script to drive. The TLS material keeps this writer and its reader.
- `push-secrets.sh` has one delivery left, the ssh container channel: the
  seeded kinds (ec2, azure and gcp) are refused from the resolved kind before
  any branch runs, the ssh branch exits first, and no store arm of any kind
  follows it. The behaviorally run gcp instance is refused with the rebuild
  remedy and reaches no store CLI at all: a gcp container reads the copy its
  build seeds. The build-path and prelude pins over `container.sh` live in
  `tests/test_engine_container_path.py`, which owns that script's static
  surface; the wrapper pins here say what a gcp container reads instead.
- `postcreate-wrapper.sh` reads the seeded file on every kind and fails fast
  when it is absent: no arm of the bootstrap is keyed on a kind and no store
  bootstrap of any spelling remains.

The behavioral run drives a stand-in resolver (answering `resolve-instance`
with `KIND=gcp`) and a `gcloud` stub that records every argv: the refusal
must come before any store call, which the empty log proves.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from conftest import _function_body
from devcontainer_config.hostprobe import read_positive_seconds
from superseded_terms import hits_in

_REPO_ROOT = Path(__file__).resolve().parent.parent
_RD_DIR = _REPO_ROOT / ".devcontainer" / "remote-docker"
_CERTS_SH = _RD_DIR / "certs.sh"
_PUSH_SECRETS_SH = _RD_DIR / "push-secrets.sh"
_POSTCREATE_SH = _REPO_ROOT / ".devcontainer" / "postcreate-wrapper.sh"

_TIMEOUT_ENV_VAR = "GCP_SECRETS_PATH_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_BASH_BIN = shutil.which("bash")
_RESOLVER_CONTEXT = "resolver-context-must-not-win"
_DELIVERY_PROJECT = "general-dev"
_DELIVERY_INSTANCE = "fake-inst"

# The kinds whose container is seeded at build time, one refusal for all of them.
_SEEDED_KINDS = ("ec2", "azure", "gcp")


def _certs_text() -> str:
    return _CERTS_SH.read_text(encoding="utf-8")


def _push_secrets_text() -> str:
    return _PUSH_SECRETS_SH.read_text(encoding="utf-8")


def _postcreate_text() -> str:
    return _POSTCREATE_SH.read_text(encoding="utf-8")


def _sh_function_body(name: str, text: str) -> str:
    return _function_body(name, text=text)


# ---------------------------------------------------------------------------
# certs.sh: the gcp publish and install arms. The TLS path is untouched.
# ---------------------------------------------------------------------------


def test_certs_sh_gcp_publish_demands_gcloud_alone() -> None:
    text = _certs_text()
    publish_arm = text[text.index("  publish)") : text.index("  *)")]
    gcp_at = publish_arm.index('rd_engine_kind)" = "gcp"')
    gcp_arm = publish_arm[gcp_at : publish_arm.index("else", gcp_at)]
    assert "rd_require_cmd gcloud" in gcp_arm
    assert "run_certs publish" in gcp_arm, (
        "the module dispatches on the kind and resolves the record's project and prefix"
    )
    assert "--region" not in gcp_arm, "no aws region rides a gcp publish"
    assert "AWS_PROFILE" not in gcp_arm
    assert "rd_require_aws_config" not in gcp_arm
    assert "rd_check_aws_auth" not in gcp_arm
    # The azure and ec2 arms keep their exact shapes.
    assert 'rd_engine_kind)" = "azure"' in publish_arm
    assert (
        'AWS_PROFILE="$REMOTE_AWS_PROFILE" run_certs publish --region '
        '"$REMOTE_AWS_REGION"' in publish_arm
    )


def test_certs_sh_gcp_install_refuses_naming_the_make_target() -> None:
    """A gcp VM has no run-command channel: the install is boot-applied and
    the make target owns the drift compare, the reboot and the wait."""
    text = _certs_text()
    install_arm = text[text.index("  install)") : text.index("  publish)")]
    gcp_at = install_arm.index('rd_engine_kind)" = "gcp"')
    gcp_arm = install_arm[gcp_at : install_arm.index("else", gcp_at)]
    assert "rd_fail" in gcp_arm
    assert "make cert-install INSTANCE=" in gcp_arm, (
        "the refusal names the target that owns the boot-applied flow"
    )
    assert "transport install-material" not in gcp_arm, (
        "the ec2 transport never reaches a gcp VM through this script"
    )
    assert "transport_azure install-material" not in gcp_arm


# ---------------------------------------------------------------------------
# push-secrets.sh: one delivery, and the seeded kinds refused before it.
# ---------------------------------------------------------------------------


def test_push_secrets_refuses_the_seeded_kinds_before_the_ssh_delivery() -> None:
    text = _push_secrets_text()
    ssh_branch_at = text.index('if [ "${KIND:-}" = "ssh" ]')
    ssh_exit_at = text.index("exit 0", ssh_branch_at)
    case_at = text.index('case "$(rd_engine_kind)" in')
    refusal_at = text.index("engine has no store to publish secrets to")
    assert case_at < refusal_at < ssh_branch_at, (
        "the seeded kinds' refusal is decided from the resolved kind before the "
        "delivery runs"
    )
    refusal_case = text[case_at : text.index(";;", case_at)]
    for kind in _SEEDED_KINDS:
        assert kind in refusal_case, (
            f"one refusal serves every kind whose container the build seeds, "
            f"{kind} included"
        )
    assert ssh_branch_at < ssh_exit_at < len(text), "the ssh delivery stays"
    for branch in ('if [ "${KIND:-}" = "azure" ]', 'if [ "${KIND:-}" = "gcp" ]'):
        assert branch not in text, (
            "no store branch remains: every kind that held one is refused "
            "before the branches run"
        )


def test_push_secrets_names_no_store_of_any_kind() -> None:
    """The store publish, its probe-then-publish helper, the legacy removal it
    ran and the input that gated them are gone with the last store kind. The
    names of what was removed are read from the superseded list; this file
    spells none of them."""
    text = _push_secrets_text()
    assert hits_in(text) == [], (
        "push-secrets.sh names no interface the profile build superseded: the "
        "gcp publish, its helpers and the input that gated them are on that "
        "list (the list is tests/data/superseded-references.txt)"
    )
    for tool in ("gcloud", "aws", "az ", "secrets describe"):
        assert tool not in text, (
            f"no {tool.strip()} call remains: the script's one channel is docker"
        )
    assert "shell-env" not in text, "no store entry of any spelling is named"


def _fake_resolver_bin(tmp_path: Path, kind: str) -> str:
    """A PATH directory whose python3 answers resolve-instance for `kind`.

    The resolve answer is the address block lib.sh's export loop consumes.
    """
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
        f"INSTANCE={_DELIVERY_INSTANCE}\n"
        f"KIND={kind}\n"
        f"DOCKER_CONTEXT={_RESOLVER_CONTEXT}\n"
        f"CERTS_DIR={bin_dir.parent}\n"
        "RD_TEST_BLOCK\n"
        "  exit 0\n"
        "fi\n"
        f'exec "{real_python}" "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(bin_dir)


def _fake_gcloud_bin(tmp_path: Path, log: Path) -> str:
    """A PATH directory whose gcloud records every argv and succeeds at nothing."""
    bin_dir = tmp_path / "gcloud-bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "gcloud"
    fake.write_text(
        '#!/bin/sh\nprintf \'%s\\n\' "$*" >> "$FAKE_GCLOUD_LOG"\nexit 1\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return str(bin_dir)


def test_push_secrets_for_a_gcp_instance_is_refused_and_reaches_no_store(
    tmp_path: Path,
) -> None:
    """The gcp run exits non-zero naming the rebuild that reseeds the container,
    and no store CLI runs: the store it named is gone."""
    (tmp_path / "shell.env").write_text("export HOST_PROXY='false'\n", encoding="utf-8")
    gcloud_log = tmp_path / "gcloud-calls.log"
    gcloud_log.write_text("", encoding="utf-8")
    bin_dir = Path(_fake_resolver_bin(tmp_path, "gcp"))
    gcloud_bin = Path(_fake_gcloud_bin(tmp_path, gcloud_log))

    env = dict(os.environ)
    env.update(
        PATH=f"{bin_dir}:{gcloud_bin}:{env.get('PATH', '')}",
        PROJECT_NAME=_DELIVERY_PROJECT,
        SHELL_ENV_SOURCE=str(tmp_path / "shell.env"),
        REPO_SHELL_ENV=str(tmp_path / "shell.env"),
        FAKE_GCLOUD_LOG=str(gcloud_log),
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

    assert result.returncode != 0, result.stdout[-400:]
    assert "no store" in result.stderr, result.stderr
    assert "rebuild" in result.stderr, (
        "the refusal names the rebuild that reseeds the container"
    )
    assert "Secrets published" not in result.stdout, (
        "a refused run does not say it published"
    )
    assert gcloud_log.read_text(encoding="utf-8") == "", (
        "no store call of any kind: the refusal stops the run before any gcloud "
        f"call ({gcloud_log.read_text(encoding='utf-8')!r})"
    )


# ---------------------------------------------------------------------------
# postcreate-wrapper.sh: the seeded file is the only source.
# ---------------------------------------------------------------------------


def test_postcreate_fails_fast_with_no_branch_keyed_on_any_kind() -> None:
    body = _sh_function_body("bootstrap_secrets", _postcreate_text())
    assert 'if [ -f "${SHELL_ENV}" ]' in body, "the file-present branch wins first"
    for kind in _SEEDED_KINDS:
        assert kind not in body, (
            f"no arm of the bootstrap is keyed on {kind}: the container of "
            "every kind reads the copy its build seeded"
        )
    assert "Parameter Store" not in body
    assert "Key Vault" not in body
    assert "Secret Manager" not in body
    failure = _sh_function_body("fail_bootstrap", _postcreate_text())
    assert "rebuild" in failure, (
        "the fall-through's remedy names the rebuild that seeds the file"
    )
    for kind in _SEEDED_KINDS:
        assert kind not in failure, (
            f"the fall-through names no kind ({kind}): every kind's build "
            "seeds, so the remedy is one sentence"
        )


def test_postcreate_declares_no_store_knob_and_names_no_superseded_surface() -> None:
    text = _postcreate_text()
    assert hits_in(text) == [], (
        "the wrapper names no interface the profile build superseded: the gcp "
        "bootstrap's own knobs are on that list, and they are gone with the "
        "read they served (the list is tests/data/superseded-references.txt)"
    )


# ---------------------------------------------------------------------------
# the docs and skills: one way to start a container, no store kind left.
# ---------------------------------------------------------------------------


def _doc(relative: str) -> str:
    return (_REPO_ROOT / relative).read_text(encoding="utf-8")


def test_the_docs_state_one_path_and_no_store_kind() -> None:
    """Every document that described the gcp store states the seed instead.

    The Secrets model names no kind that holds a store copy; the environment
    files document says every engine seeds; the environment setup document
    counts the TLS-and-checksum secrets alone; the gcp requirements document
    lists the four secret vehicles the platform unit creates; the remote
    docker README's channels are the ssh delivery and the seed; and the
    example shell.env's header says the file is seeded, not published."""
    devcontainer = _doc("docs/devcontainer.md")
    for gone in (
        "the one kind that still holds a store copy",
        "Gcp-engine mode",
        "bootstraps from its",
        "postCreate fetch",
        "store copy its",
    ):
        assert gone not in devcontainer, (
            f"docs/devcontainer.md still carries {gone!r}: no kind holds a "
            "store copy, and the Secrets model says the seed alone"
        )
    environment_files = _doc("docs/environment-files.md")
    assert "also publish it" not in environment_files, (
        "docs/environment-files.md still says a kind publishes the payload "
        "beside the seed: the seed is the one channel"
    )
    environment_setup = _doc("docs/environment-setup.md")
    assert "five Secret Manager secrets" not in environment_setup, (
        "docs/environment-setup.md still counts five per-instance secrets: "
        "the TLS trio and the checksum are four"
    )
    gcp_requirements = _doc("docs/gcp-requirements.md")
    assert "Five secret vehicles" not in gcp_requirements, (
        "docs/gcp-requirements.md still counts five secret vehicles in its "
        "platform section: the TLS trio and the checksum are four"
    )
    assert "The five secrets exist" not in gcp_requirements, (
        "docs/gcp-requirements.md still verifies five secrets: the TLS trio "
        "and the checksum are four, and no shell-env vehicle exists"
    )
    readme = _doc(".devcontainer/remote-docker/README.md")
    assert "Secret Manager instead" not in readme and "store copy" not in readme, (
        "the remote docker README still describes a gcp store copy and its "
        "publish: every engine's build seeds the payload"
    )
    shell_env_example = _doc("shell.env.example")
    assert "publish it to their store" not in shell_env_example, (
        "shell.env.example still says the store kinds publish the file: every "
        "build seeds it"
    )


def test_the_doctor_skill_names_no_store_copy_finding() -> None:
    """The doctor's drift list has no store-copy comparison left to name.

    The Secret Manager copy of the configuration was the one store kind's
    finding; no kind holds a copy, so the finding and its drift row are gone
    and the azure sentence names every kind as seeded."""
    skill = _doc(".agents/skills/gd-env-doctor/SKILL.md")
    assert "Secret Manager copy" not in skill, (
        "the env doctor skill still names a Secret Manager copy of the "
        "configuration: no kind holds one to compare"
    )
    assert "no kind has a store copy" in skill, (
        "the env doctor skill's seeded-kinds sentence says neither kind has a "
        "store copy, every kind included"
    )
