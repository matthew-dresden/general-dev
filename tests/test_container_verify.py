"""Text-level tests for container.sh's profile push, verify and diff wiring.

`tests/test_profile_push_wire.py` runs the targets end to end over stand-ins. What cannot be seen
from a run is the shape of the script, so these cases read its text, as
`tests/test_postcreate_hooks.py` (postCreate) and `tests/test_make_exec.py` (the exec and shell
dispatch) do for theirs. They pin
what makes the wiring safe and what keeps it from growing a second path:

- the script is dispatch: it asks for one container and runs one command of
  `devcontainer_config.cli` with the profile file, the container and the user, and no check, no
  write and no value is made in shell;
- one place builds that call, so the three commands cannot address different containers;
- the manifest path is gone entirely: its commands, its functions and its file name are not in
  the script, and no replacement was kept beside the profile path;
- `up` and a build push through the same seam.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import _function_body

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CONTAINER_SH = _REPO_ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_MAKEFILE = _REPO_ROOT / "Makefile"

# What the profile commands are called in the script's dispatch, and in the CLI they run.
_COMMANDS = {
    "push-creds": ("rdc_push_profile", "profile-push"),
    "verify": ("rdc_verify_container", "profile-verify"),
    "profile-diff": ("rdc_profile_diff", "profile-diff"),
}


def _container_sh_text() -> str:
    return _CONTAINER_SH.read_text(encoding="utf-8")


def _makefile_text() -> str:
    return _MAKEFILE.read_text(encoding="utf-8")


def _sh_function_body(name: str) -> str:
    """A container.sh function body, via the shared brace-depth scanner.

    `_function_body` defaults to the postCreate script; passing container.sh's own text points the
    same scanner at this script.
    """
    return _function_body(name, text=_container_sh_text())


def test_container_sh_exists_so_this_module_cannot_pass_vacuously() -> None:
    assert _CONTAINER_SH.is_file(), f"no container.sh at {_CONTAINER_SH}"


@pytest.mark.parametrize(("command", "names"), list(_COMMANDS.items()))
def test_dispatch_routes_each_profile_command_to_its_function(
    command: str, names: tuple[str, str]
) -> None:
    function, _ = names
    assert re.search(
        rf"^\s*{re.escape(command)}\)\s+rdc_require_docker && {function} ;;",
        _container_sh_text(),
        re.MULTILINE,
    ), f"the {command} command must dispatch to {function}"


def test_usage_names_every_command_that_acts_on_the_profile() -> None:
    usage = re.search(r"rd_die \"usage:.*\"", _container_sh_text())
    assert usage is not None, "no usage string found in container.sh"
    for command in _COMMANDS:
        assert command in usage.group(0), f"the usage string does not name {command}"


@pytest.mark.parametrize(("command", "names"), list(_COMMANDS.items()))
def test_each_profile_command_runs_its_cli_subcommand(command: str, names: tuple[str, str]) -> None:
    function, subcommand = names
    body = _sh_function_body(function)
    assert subcommand in body, f"{function} does not run {subcommand}"
    assert "mktemp" not in body, "no value is written to a file on this machine"
    assert "docker exec" not in body and "rd_docker exec" not in body, (
        "nothing is run in the container from shell: the command does it"
    )


def test_one_place_builds_the_call_of_the_profile_commands() -> None:
    """The profile file, the container and the user are given to the CLI in one spot, so push,
    verify and diff act on the same container for the same profile."""
    text = _container_sh_text()
    assert text.count('--profile-file "$PROFILE_FILE"') == 1
    assert (
        text.count('--profile-file "$PROFILE_FILE" --container "$id" --user "$CONTAINER_USER"') == 1
    )
    assert "python3 -m devcontainer_config.cli" in text


def test_the_call_is_built_where_the_one_container_is_asked_for() -> None:
    """A push, a check and a diff are for one container of one profile: the single-container
    contract `rdc_require_container` owns, and the profile file `make` selected."""
    text = _container_sh_text()
    holders = [
        name
        for name in re.findall(r"^(rdc_\w+)\(\) \{", text, re.MULTILINE)
        if '--profile-file "$PROFILE_FILE"' in _sh_function_body(name)
    ]
    assert len(holders) == 1, f"the call is built in {holders}"
    body = _sh_function_body(holders[0])
    assert "rdc_require_container" in body
    assert "PYTHONPATH=" in body


def test_up_and_a_build_push_through_the_same_function() -> None:
    assert re.search(r"^\s*rdc_push_profile\s*$", _sh_function_body("rdc_up"), re.MULTILINE), (
        "rdc_up must push the profile into the container that exists"
    )
    assert re.search(r"^\s*rdc_push_profile\s*$", _sh_function_body("rdc_build"), re.MULTILINE), (
        "rdc_build must end with rdc_push_profile"
    )


@pytest.mark.parametrize(
    "gone",
    [
        "rdc_push_creds",
        "rdc_push_git_creds",
        "push-git-creds",
        "rdc_seed_git_credentials",
        "rdc_verify_one",
        "creds-fragments",
        "git-creds-seed",
        "git-creds-verify",
        "hostcreds.map",
        "--print-git-hosts",
        ".hostcreds/${name}.env",
    ],
)
def test_nothing_of_the_manifest_path_is_left_in_container_sh(gone: str) -> None:
    """No caller outside this script needed an alias, so none was kept."""
    assert gone not in _container_sh_text()


def test_nothing_in_container_sh_writes_the_credential_helper_key() -> None:
    """A `credential.helper` write in `~/.gitconfig` is undone by the next VS Code attach."""
    assert not re.search(r"git config[^\n]*credential\.helper", _container_sh_text())


def test_the_remote_clone_asks_for_the_credential_by_the_whole_url() -> None:
    """The URL carries the repository path, so the machine's per-org username rule applies."""
    assert "printf 'url=%s\\n\\n'" in _sh_function_body("rdc_git_credentials")
    assert 'creds="$(rdc_git_credentials "$url")"' in _sh_function_body(
        "rdc_seed_clone_from_origin"
    )


@pytest.mark.parametrize(
    ("target", "call"),
    [
        ("push-creds", "$(call CONTAINER_FOR_PROFILE,push-creds)"),
        ("verify-container", "$(call CONTAINER_FOR_PROFILE,verify,$(UNSAVED_PROFILE_OK))"),
        ("profile-diff", "$(call CONTAINER_FOR_PROFILE,profile-diff,$(UNSAVED_PROFILE_OK))"),
    ],
)
def test_makefile_delegates_each_profile_target_to_container_sh(target: str, call: str) -> None:
    text = _makefile_text()
    rule = re.search(rf"^{re.escape(target)}:\n((?:\t.*\n)+)", text, re.MULTILINE)
    assert rule is not None, f"no {target} target in the Makefile"
    assert call in rule.group(1)
    assert 'INSTANCE="$(INSTANCE)" $(3) $(CONTAINER_SH) $(1)' in text, (
        "the define every one of them calls runs the script with the caller's INSTANCE"
    )
    assert "push-git-creds" not in text, "the old target must be replaced, not kept beside"


def test_makefile_creds_init_runs_the_cli_subcommand_on_the_host_for_the_selected_profile() -> None:
    text = _makefile_text()
    creds = re.search(r"^creds-init:\n((?:\t.*\n)+)", text, re.MULTILINE)
    assert creds is not None, "no creds-init target in the Makefile"
    recipe = creds.group(1)
    assert "PYTHONPATH=$(PYTHON_SRC_PATH)" in recipe
    assert 'python3 -m devcontainer_config.cli creds-init --profile-file "$$PROFILE_FILE"' in recipe
    assert "$(CREDS_INIT_ARGS)" in recipe
