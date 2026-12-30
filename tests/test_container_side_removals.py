"""What a profile replaces on the container side is gone, and what survives is still
there.

A profile decides the container's git identity, its AWS profiles and its Claude
settings, and a push writes them (`docs/profiles.md`). So the container no longer
carries a second way to decide each of those: the postCreate steps that merged a Claude
settings file and rendered `~/.aws/config` from a map of AWS profiles, the `[user]`
section of the global git config, the profile map that every engine published and
fetched, the answers and private files that held the identity and the AWS profiles, and
the GCP secret that held the profile map.

The names of what was removed are not written here.
`tests/data/superseded-references.txt` lists them, and
`tests/test_superseded_references.py` fails on one in any tracked file. What stays here
is what a scan of text cannot see: the settings the one shell fragment writes, the
fields the interview declares, the files the render produces, the ids the code composes,
and what survives the removal, so a later change cannot remove it unnoticed.

These cases read the files as text, run the one shell fragment that holds a decision
(the git settings written into the global config), or call a function of
`devcontainer_config`.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
from pathlib import Path

import pytest
from conftest import _function_body
from devcontainer_config import answers, certs, render, repo
from docker_stub import command_timeout
from gd_kit.executables import resolve_executable
from superseded_terms import hits_in

_ROOT = repo.find_root(Path(__file__).resolve().parent)
_DEVCONTAINER = _ROOT / ".devcontainer"
_REMOTE_DOCKER = _DEVCONTAINER / "remote-docker"
_POSTCREATE = _DEVCONTAINER / ".devcontainer.postcreate.sh"
_FUNCTIONS = _DEVCONTAINER / "devcontainer-functions.sh"
_TESTS = Path(__file__).resolve().parent


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _functions_text() -> str:
    return _text(_FUNCTIONS)


# ---------------------------------------------------------------------------
# 1. the global git config
# ---------------------------------------------------------------------------

# What the container's global git config holds once the profile's own identity files
# carry the identity: the editor, the push default, the trusted directories and the
# pagers.
_KEPT_GIT_SETTINGS = {
    "core.editor",
    "push.autosetupremote",
    "safe.directory",
    "pager.branch",
    "pager.config",
    "pager.diff",
    "pager.log",
    "pager.show",
    "pager.status",
    "pager.tag",
}


def _configure_git_shared_settings(tmp_path: Path) -> dict[str, str]:
    """The settings `configure_git_shared` appends to the global git config, as git
    reads them.

    The function writes a here-document to `/home/<user>/.gitconfig`, a path a test
    cannot own, so the here-document is lifted out of the function and given to `git
    config --file`, which is how git itself would read it.
    """
    body = _function_body("configure_git_shared", _functions_text())
    match = re.search(r'cat <<EOF >> "\$\{gitconfig\}"\n(.*?)\nEOF\n', body, re.DOTALL)
    assert match, (
        "configure_git_shared no longer appends one here-document; update this case"
    )
    config = tmp_path / "gitconfig"
    config.write_text(match.group(1) + "\n", encoding="utf-8")
    done = subprocess.run(
        [resolve_executable("git"), "config", "--file", str(config), "--list"],
        capture_output=True,
        text=True,
        check=True,
        timeout=command_timeout(),
    )
    pairs = (line.split("=", 1) for line in done.stdout.splitlines())
    return {key: value for key, value in pairs}


def test_postcreate_writes_no_user_section_and_keeps_the_non_identity_git_settings(
    tmp_path: Path,
) -> None:
    settings = _configure_git_shared_settings(tmp_path)

    assert not [key for key in settings if key.startswith("user.")], (
        "the container's git identity is the profile's (docs/profiles.md), written by "
        "the push"
    )
    assert set(settings) == _KEPT_GIT_SETTINGS
    assert settings["core.editor"] == "vim"
    assert settings["push.autosetupremote"] == "true"
    assert settings["safe.directory"] == "*"
    assert {value for key, value in settings.items() if key.startswith("pager.")} == {
        "false"
    }


def test_configure_git_asks_the_environment_for_the_provider_url_alone() -> None:
    """The credential helper's host and the SSH rewrite stay; the identity variables
    go."""
    git = _function_body("configure_git")
    shared = _function_body("configure_git_shared", _functions_text())

    assert "GIT_PROVIDER_URL" in git
    assert '"${2' not in shared and '"${3' not in shared, (
        "the function takes the user only"
    )
    assert "DEFAULT_GIT_BRANCH" in _function_body("main"), (
        "the branch check is not an identity"
    )
    assert "insteadOf" in _functions_text(), "the SSH to HTTPS rewrite stays"


# ---------------------------------------------------------------------------
# 2. the private files
# ---------------------------------------------------------------------------


def test_private_files_are_shell_env_and_the_environment_json_only() -> None:
    """The Makefile and `repo` agree on the list (`test_private_files_consistency`), so
    each is read here: the tuple, the Makefile assignment and the examples."""
    assert repo.PRIVATE_FILES == (
        "shell.env",
        "devcontainer-environment-variables.json",
    )

    assignment = re.search(
        r"^PRIVATE_FILES \?= (.*)$", _text(_ROOT / "Makefile"), re.MULTILINE
    )
    assert assignment, "the Makefile no longer assigns PRIVATE_FILES with ?="
    assert assignment.group(1).split() == list(repo.PRIVATE_FILES)

    for relative in repo.PRIVATE_FILES:
        assert (_ROOT / repo.example_for(relative)).is_file(), (
            f"{relative} has no example"
        )


def test_the_examples_keep_the_provider_host_and_the_branch_check() -> None:
    assert "GIT_PROVIDER_URL" in _text(_ROOT / "shell.env.example"), (
        "the provider host stays"
    )
    assert "DEFAULT_GIT_BRANCH" in _text(_ROOT / "shell.env.example"), (
        "the branch check stays"
    )


def test_the_provider_templates_the_push_renders_are_shipped() -> None:
    for provider in (
        "anthropic-oauth",
        "anthropic-api-key",
        "bedrock",
        "zai",
        "openrouter",
    ):
        assert (_DEVCONTAINER / "claude-providers" / f"{provider}.json").is_file()


# ---------------------------------------------------------------------------
# 3. the interview
# ---------------------------------------------------------------------------


def test_answers_have_no_identity_or_aws_fields() -> None:
    """No field of the interview is named for what a profile holds: each name, as a
    quoted key and as a bare word, is found by no superseded term."""
    superseded = sorted(
        field.name
        for field in answers.FIELDS
        if hits_in(f'"{field.name}"') or hits_in(field.name)
    )

    assert superseded == [], (
        f"the interview still asks for what a profile holds: {superseded}"
    )


def _local_answers() -> dict[str, object]:
    return {
        "backend": "local",
        "developer_name": "Ada Lovelace",
        "git_provider_url": "github.com",
        "default_git_branch": "main",
        "template_name": "python-service",
        "local_docker_context": "desktop-linux",
        "host_proxy": False,
    }


def test_render_all_writes_two_files_and_neither_carries_an_identity_or_aws_variable(
    tmp_path: Path,
) -> None:
    try:
        rendered = render.render_all(_local_answers(), _ROOT, tmp_path)
    except answers.AnswerError as exc:
        pytest.fail(f"the interview still asks for what a profile holds: {exc}")

    assert set(rendered) == {"shell.env", "devcontainer-environment-variables.json"}
    for relative, content in rendered.items():
        assert hits_in(content) == [], (
            f"{relative} still carries what a profile replaced"
        )
    assert "GIT_PROVIDER_URL='github.com'" in rendered["shell.env"]
    assert (
        json.loads(rendered["devcontainer-environment-variables.json"])["containerEnv"][
            "GIT_PROVIDER_URL"
        ]
        == "github.com"
    )


# ---------------------------------------------------------------------------
# 4. the shell.env on every engine (the profile map is gone from all of them)
# ---------------------------------------------------------------------------


def test_the_shell_env_reaches_every_engine_through_its_one_channel() -> None:
    push = _text(_REMOTE_DOCKER / "push-secrets.sh")
    wrapper = _text(_DEVCONTAINER / "postcreate-wrapper.sh")

    assert "> '${workspace}/shell.env'" in push, (
        "an ssh engine's containers receive shell.env, the one delivery left"
    )
    assert "gcloud" not in push, (
        "no Secret Manager publish remains: a gcp container reads the copy its "
        "build seeded, like an ssh, an EC2 or an azure one"
    )
    assert "keyvault" not in push, (
        "no Key Vault publish remains: an azure container reads the copy its "
        "build seeded, like an ssh or an EC2 one"
    )
    assert "keyvault" not in wrapper and "vault.azure.net" not in wrapper, (
        "no bootstrap fetches shell.env from a Key Vault: an azure container "
        "reads the copy its build seeded"
    )
    assert "Parameter Store" not in wrapper and "Secret Manager" not in wrapper, (
        "no bootstrap fetches shell.env from any store: the container of every "
        "kind reads the copy its build seeded"
    )


# ---------------------------------------------------------------------------
# 5. the GCP platform module (decision D12)
# ---------------------------------------------------------------------------


def test_gcp_platform_module_declares_the_tls_secrets_as_one_list() -> None:
    """The platform unit's secret list holds the TLS material and the checksum
    beside it, and nothing else: the configuration-payload vehicle existed only
    for the store entry this release stopped writing, and its leaf is gone from
    the list the secret resource and its binding iterate."""
    module = _ROOT / "provider" / "gcp" / "modules" / "platform"
    text = _text(module / "main.tf")
    leaves = re.search(r"secret_leaves = \[(.*?)\]", text, re.DOTALL)
    assert leaves, "the platform unit no longer declares its secrets as one list"

    for leaf in (
        certs.GCP_SERVER_KEY_ID,
        certs.GCP_SERVER_CERT_ID,
        certs.GCP_CA_ID,
        certs.GCP_CHECKSUM_ID,
    ):
        assert f'"{leaf}",' in leaves.group(1), f"the TLS leaf {leaf!r} stays"
    assert "shell-env" not in leaves.group(1), (
        "the configuration payload has no vehicle: a gcp container reads the "
        "copy its build seeds"
    )


def test_the_gcp_secret_ids_the_code_composes_are_the_secrets_that_stay() -> None:
    """The per-instance id tuple is the publication set alone.

    The status probe asks for exactly what the publication writes, so the
    tuple is the three TLS secrets and the checksum beside them; the retired
    configuration-payload id is a cleanup name, composed by the same rule, and
    no id of the tuple names a superseded interface.
    """
    ids = certs.gcp_instance_secret_ids("prefix")

    assert ids == (
        "prefix-tls-server-key",
        "prefix-tls-server-cert",
        "prefix-tls-ca",
        "prefix-tls-checksum",
    )
    assert [secret_id for secret_id in ids if hits_in(secret_id)] == []
    assert (
        certs.gcp_secret_id("prefix", certs.GCP_SHELL_ENV_ID) == "prefix-shell-env"
    ), "the retired leaf composes by the one rule, for the cleanup arm's by-hand list"


# ---------------------------------------------------------------------------
# 6. the AWS golden (survives the removal)
# ---------------------------------------------------------------------------


def _asserts_the_aws_golden(path: Path, renderer: str) -> list[str]:
    """The tests of `path` that compare `renderer`'s output with the golden
    `aws-config`."""
    tree = ast.parse(_text(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
            continue
        source = ast.unparse(node)
        if (
            renderer in source
            and "golden('aws-config')" in source
            and "assert" in source
        ):
            found.append(node.name)
    return found


def test_the_aws_golden_is_still_asserted_by_the_gd_kit_renderer_tests() -> None:
    golden = _TESTS / "data" / "profiles" / "golden" / "aws-config"

    assert golden.is_file()
    assert golden.read_text(encoding="utf-8").count("[profile ") == 2
    assert _asserts_the_aws_golden(
        _TESTS / "test_profile_render_other.py", "render_aws_config"
    ), "no gd_kit renderer test compares render_aws_config with the golden aws-config"
    assert _asserts_the_aws_golden(
        _TESTS / "test_profile_push_files.py", ".aws/config"
    ), "no push test compares the pushed ~/.aws/config with the golden aws-config"


def test_the_jq_parity_suite_is_gone_with_the_program_it_compared() -> None:
    assert not (_TESTS / "test_profile_aws_jq.py").exists()
