"""What a profile replaces on the container side is gone, and what survives is still there.

A profile decides the container's git identity, its AWS profiles, its Claude settings and its
opencode toggles, and a push writes them (`docs/profiles.md`). So the container no longer carries a
second way to decide each of those: the postCreate steps that merged a Claude settings file and
rendered `~/.aws/config` from a map of AWS profiles, the `[user]` section of the global git
config, the profile map that every engine published and fetched, the answers and private files that
held the identity and the AWS profiles, and the GCP secret that held the profile map.

The names of what was removed are not written here. `tests/data/superseded-references.txt` lists
them, and `tests/test_superseded_references.py` fails on one in any tracked file. What stays here
is what a scan of text cannot see: the settings the one shell fragment writes, the toggle check
that a profile still depends on, the fields the interview declares, the files the render produces,
the ids the code composes, and what survives the removal, so a later change cannot remove it
unnoticed.

These cases read the files as text, run the one shell fragment that holds a decision (the git
settings written into the global config, and the opencode toggle check), or call a function of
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
from superseded_terms import hits_in

_ROOT = repo.find_root(Path(__file__).resolve().parent)
_DEVCONTAINER = _ROOT / ".devcontainer"
_REMOTE_DOCKER = _DEVCONTAINER / "remote-docker"
_POSTCREATE = _DEVCONTAINER / ".devcontainer.postcreate.sh"
_FUNCTIONS = _DEVCONTAINER / "devcontainer-functions.sh"
_TESTS = Path(__file__).resolve().parent

_TOGGLES = ("ZAI_ENABLED", "OPENROUTER_ENABLED")


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _functions_text() -> str:
    return _text(_FUNCTIONS)


# ---------------------------------------------------------------------------
# 1. the global git config
# ---------------------------------------------------------------------------

# What the container's global git config holds once the profile's own identity files carry the
# identity: the editor, the push default, the trusted directories and the pagers.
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
    """The settings `configure_git_shared` appends to the global git config, as git reads them.

    The function writes a here-document to `/home/<user>/.gitconfig`, a path a test cannot own, so
    the here-document is lifted out of the function and given to `git config --file`, which is how
    git itself would read it.
    """
    body = _function_body("configure_git_shared", _functions_text())
    match = re.search(r'cat <<EOF >> "\$\{gitconfig\}"\n(.*?)\nEOF\n', body, re.DOTALL)
    assert match, "configure_git_shared no longer appends one here-document; update this case"
    config = tmp_path / "gitconfig"
    config.write_text(match.group(1) + "\n", encoding="utf-8")
    done = subprocess.run(
        ["git", "config", "--file", str(config), "--list"],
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
        "the container's git identity is the profile's (docs/profiles.md), written by the push"
    )
    assert set(settings) == _KEPT_GIT_SETTINGS
    assert settings["core.editor"] == "vim"
    assert settings["push.autosetupremote"] == "true"
    assert settings["safe.directory"] == "*"
    assert {value for key, value in settings.items() if key.startswith("pager.")} == {"false"}


def test_configure_git_asks_the_environment_for_the_provider_url_alone() -> None:
    """The credential helper's host and the SSH rewrite stay; the identity variables go."""
    git = _function_body("configure_git")
    shared = _function_body("configure_git_shared", _functions_text())

    assert "GIT_PROVIDER_URL" in git
    assert '"${2' not in shared and '"${3' not in shared, "the function takes the user only"
    assert "DEFAULT_GIT_BRANCH" in _function_body("main"), "the branch check is not an identity"
    assert "insteadOf" in _functions_text(), "the SSH to HTTPS rewrite stays"


# ---------------------------------------------------------------------------
# 2. the opencode toggles (survives the removal)
# ---------------------------------------------------------------------------


def _toggle_check() -> str:
    """The loop of `configure_opencode` that refuses a toggle that is not `0` or `1`."""
    body = _function_body("configure_opencode")
    start = body.index("local toggle value")
    end = body.index("\n  done\n", start) + len("\n  done")
    return body[start:end]


def _run_toggle_check(environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    script = "\n".join(
        [
            "set -euo pipefail",
            f"source '{_FUNCTIONS}'",
            "check() {",
            _toggle_check(),
            "}",
            "check",
        ]
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", **environment},
        timeout=command_timeout(),
    )


@pytest.mark.parametrize("zai", ["0", "1"])
@pytest.mark.parametrize("openrouter", ["0", "1"])
def test_configure_opencode_still_requires_the_toggles_to_be_zero_or_one(
    zai: str, openrouter: str
) -> None:
    done = _run_toggle_check({"ZAI_ENABLED": zai, "OPENROUTER_ENABLED": openrouter})

    assert done.returncode == 0, done.stdout


@pytest.mark.parametrize("toggle", _TOGGLES)
@pytest.mark.parametrize("value", [None, "", "2", "true", "yes", "01"])
def test_a_toggle_that_is_not_zero_or_one_stops_the_build_naming_the_toggle_and_the_command(
    toggle: str, value: str | None
) -> None:
    environment = {name: "1" for name in _TOGGLES}
    if value is None:
        del environment[toggle]
    else:
        environment[toggle] = value

    done = _run_toggle_check(environment)

    assert done.returncode != 0, "a toggle that is not 0 or 1 must stop provisioning"
    assert toggle in done.stdout
    assert "make build PROFILE=<name>" in done.stdout, "the fix is named"


# ---------------------------------------------------------------------------
# 3. devcontainer.json
# ---------------------------------------------------------------------------


def test_devcontainer_json_has_no_zai_or_openrouter_default() -> None:
    text = _text(_DEVCONTAINER / "devcontainer.json")
    document = json.loads(text)

    for toggle in _TOGGLES:
        assert toggle not in text, f"devcontainer.json still defaults {toggle}"
    assert not set(_TOGGLES) & set(document.get("containerEnv", {}))


# ---------------------------------------------------------------------------
# 4. the private files
# ---------------------------------------------------------------------------


def test_private_files_are_shell_env_and_the_environment_json_only() -> None:
    """The Makefile and `repo` agree on the list (`test_private_files_consistency`), so each is
    read here: the tuple, the Makefile assignment and the examples."""
    assert repo.PRIVATE_FILES == ("shell.env", "devcontainer-environment-variables.json")

    assignment = re.search(r"^PRIVATE_FILES \?= (.*)$", _text(_ROOT / "Makefile"), re.MULTILINE)
    assert assignment, "the Makefile no longer assigns PRIVATE_FILES with ?="
    assert assignment.group(1).split() == list(repo.PRIVATE_FILES)

    for relative in repo.PRIVATE_FILES:
        assert (_ROOT / repo.example_for(relative)).is_file(), f"{relative} has no example"


def test_the_examples_keep_the_provider_host_and_the_branch_check() -> None:
    assert "GIT_PROVIDER_URL" in _text(_ROOT / "shell.env.example"), "the provider host stays"
    assert "DEFAULT_GIT_BRANCH" in _text(_ROOT / "shell.env.example"), "the branch check stays"


def test_the_provider_templates_the_push_renders_are_shipped() -> None:
    for provider in ("anthropic-oauth", "anthropic-api-key", "bedrock", "zai", "openrouter"):
        assert (_DEVCONTAINER / "claude-providers" / f"{provider}.json").is_file()


# ---------------------------------------------------------------------------
# 5. the interview
# ---------------------------------------------------------------------------


def test_answers_have_no_identity_or_aws_fields() -> None:
    """No field of the interview is named for what a profile holds: each name, as a quoted key
    and as a bare word, is found by no superseded term."""
    superseded = sorted(
        field.name for field in answers.FIELDS if hits_in(f'"{field.name}"') or hits_in(field.name)
    )

    assert superseded == [], f"the interview still asks for what a profile holds: {superseded}"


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
        assert hits_in(content) == [], f"{relative} still carries what a profile replaced"
    assert "GIT_PROVIDER_URL='github.com'" in rendered["shell.env"]
    assert (
        json.loads(rendered["devcontainer-environment-variables.json"])["containerEnv"][
            "GIT_PROVIDER_URL"
        ]
        == "github.com"
    )


# ---------------------------------------------------------------------------
# 6. the shell.env on every engine (the profile map is gone from all of them)
# ---------------------------------------------------------------------------


def test_the_shell_env_is_still_published_and_fetched_on_every_engine() -> None:
    push = _text(_REMOTE_DOCKER / "push-secrets.sh")
    wrapper = _text(_DEVCONTAINER / "postcreate-wrapper.sh")

    assert "--name shell-env" in push, "azure publishes shell-env to the Key Vault"
    assert '"${prefix}-shell-env"' in push, "gcp publishes shell-env to Secret Manager"
    assert '"${SSM_PREFIX}/shell.env"' in push, "ec2 publishes shell.env to Parameter Store"
    assert "> '${workspace}/shell.env'" in push, "an ssh engine's containers receive shell.env"
    assert 'fetch_key_vault_secret "${token}" "shell-env"' in wrapper
    assert '"${DEVCONTAINER_SECRETS_PREFIX}-shell-env"' in wrapper
    assert 'fetch_parameter "${region}" "shell.env"' in wrapper


# ---------------------------------------------------------------------------
# 7. the GCP platform module (decision D12)
# ---------------------------------------------------------------------------


def test_gcp_platform_module_declares_its_secrets_as_one_list_that_holds_the_shell_env() -> None:
    module = _ROOT / "provider" / "gcp" / "modules" / "platform"
    text = _text(module / "main.tf")
    leaves = re.search(r"secret_leaves = \[(.*?)\]", text, re.DOTALL)
    assert leaves, "the platform unit no longer declares its secrets as one list"

    assert '"shell-env"' in leaves.group(1), "the shell.env secret stays"


def test_the_gcp_secret_ids_the_code_composes_are_the_secrets_that_stay() -> None:
    ids = certs.gcp_instance_secret_ids("prefix")

    assert "prefix-shell-env" in ids
    assert [secret_id for secret_id in ids if hits_in(secret_id)] == []


# ---------------------------------------------------------------------------
# 8. the AWS golden (survives the removal)
# ---------------------------------------------------------------------------


def _asserts_the_aws_golden(path: Path, renderer: str) -> list[str]:
    """The tests of `path` that compare `renderer`'s output with the golden `aws-config`."""
    tree = ast.parse(_text(path))
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or not node.name.startswith("test_"):
            continue
        source = ast.unparse(node)
        if renderer in source and "golden('aws-config')" in source and "assert" in source:
            found.append(node.name)
    return found


def test_the_aws_golden_is_still_asserted_by_the_gd_kit_renderer_tests() -> None:
    golden = _TESTS / "data" / "profiles" / "golden" / "aws-config"

    assert golden.is_file()
    assert golden.read_text(encoding="utf-8").count("[profile ") == 2
    assert _asserts_the_aws_golden(_TESTS / "test_profile_render_other.py", "render_aws_config"), (
        "no gd_kit renderer test compares render_aws_config with the golden aws-config"
    )
    assert _asserts_the_aws_golden(_TESTS / "test_profile_push_files.py", ".aws/config"), (
        "no push test compares the pushed ~/.aws/config with the golden aws-config"
    )


def test_the_jq_parity_suite_is_gone_with_the_program_it_compared() -> None:
    assert not (_TESTS / "test_profile_aws_jq.py").exists()
