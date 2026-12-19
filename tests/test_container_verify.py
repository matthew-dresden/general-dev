"""Text-level tests for container.sh's hostcreds push and verify wiring.

container.sh drives docker, so this hermetic suite cannot run it: like
`tests/test_postcreate_hooks.py` (postCreate) and
`tests/test_make_exec.py` (the exec/shell dispatch), every assertion here
reads the script's text and the dispatch structure instead of executing
anything. A live container build is the only way to observe the pushes
land; what these tests pin are the properties that make the pushes safe
when they run:

- the generalization is complete: `rdc_push_creds` replaces
  `rdc_push_git_creds` at every call site, and the old name is gone
  entirely (no caller outside this script needed an alias, so none exists);
- a resolved value never rides a docker exec's argv: each fragment is
  piped from the host-side file over stdin, and the git credential still
  travels inside the heredoc the original fix shipped;
- the git half seeds every account the machine routes origin's host to through
  the tested `gitcreds` CLI, and never writes `credential.helper` itself, which
  the VS Code extension would undo on its next attach;
- every name the CLI prints is re-validated in shell before it becomes
  part of a path, defense in depth against a corrupted list;
- `make verify-container`'s checks exist and are gated exactly as
  designed: git only when the manifest names a git-source host, aws only
  when an aws-export fragment is present.
"""

from __future__ import annotations

import re
from pathlib import Path

from conftest import _function_body

_REPO_ROOT = Path(__file__).resolve().parent.parent
_CONTAINER_SH = _REPO_ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_MAKEFILE = _REPO_ROOT / "Makefile"

_STARTUP_BLOCK_MARKER = "# hostcreds-credential-startup-block"


def _container_sh_text() -> str:
    return _CONTAINER_SH.read_text(encoding="utf-8")


def _makefile_text() -> str:
    return _MAKEFILE.read_text(encoding="utf-8")


def _sh_function_body(name: str) -> str:
    """A container.sh function body, via the shared brace-depth scanner.

    `_function_body` defaults to the postCreate script; passing
    container.sh's own text points the same scanner at this script.
    """
    return _function_body(name, text=_container_sh_text())


def test_container_sh_exists_so_this_module_cannot_pass_vacuously() -> None:
    assert _CONTAINER_SH.is_file(), f"no container.sh at {_CONTAINER_SH}"


def test_dispatch_has_a_verify_case_routing_to_rdc_verify_container() -> None:
    text = _container_sh_text()
    assert re.search(
        r"^\s*verify\)\s+rdc_require_docker && rdc_verify_container ;;", text, re.MULTILINE
    ), "the verify command must dispatch to rdc_verify_container"


def test_dispatch_and_usage_replace_push_git_creds_with_push_creds() -> None:
    text = _container_sh_text()
    assert re.search(
        r"^\s*push-creds\)\s+rdc_require_docker && rdc_push_creds ;;", text, re.MULTILINE
    ), "the push-creds command must dispatch to rdc_push_creds"
    usage = re.search(r"rd_die \"usage:.*\"", text)
    assert usage is not None, "no usage string found in container.sh"
    assert "push-creds" in usage.group(0)
    assert "verify" in usage.group(0)
    assert "push-git-creds" not in usage.group(0)


def test_old_push_git_creds_name_is_gone_entirely() -> None:
    """No external caller needed the alias (verified by grep before the
    rename), so the old name must not survive anywhere in the script."""
    text = _container_sh_text()
    assert "rdc_push_git_creds" not in text
    assert "push-git-creds" not in text


def test_up_pushes_creds_and_build_ends_with_the_profile_push() -> None:
    """`up` still pushes through `rdc_push_creds`; a build ends at the profile push seam.

    The seam is `rdc_push_profile`, which a build runs last and which does not take the old path
    (`tests/test_profile_build.py` pins its place and that `rdc_push_creds` is not in the build).
    """
    assert re.search(r"^\s*rdc_push_creds\s*$", _sh_function_body("rdc_up"), re.MULTILINE), (
        "rdc_up must call rdc_push_creds"
    )
    assert re.search(r"^\s*rdc_push_profile\s*$", _sh_function_body("rdc_build"), re.MULTILINE), (
        "rdc_build must end with rdc_push_profile"
    )


def test_rdc_push_creds_resolves_fragments_on_the_host_through_the_cli() -> None:
    body = _sh_function_body("rdc_push_creds")
    assert "mktemp -d" in body, "the fragment directory must be a fresh temp dir"
    assert "python3 -m devcontainer_config.cli creds-fragments --output-dir" in body
    assert "PYTHONPATH=" in body


def test_fragment_directory_is_removed_by_a_trap_inside_a_subshell() -> None:
    """The trap must not replace the script-level EXIT trap rdc_write_override_config
    arms for its override config, so the whole push runs in one subshell."""
    body = _sh_function_body("rdc_push_creds")
    assert "trap 'rm -rf \"$frag_dir\"' EXIT" in body
    assert re.search(r"^\s+\($", body, re.MULTILINE), "the push body must open a subshell"
    assert re.search(r"^\s+\)$", body, re.MULTILINE), "the push body must close its subshell"
    assert "subshell" in body, "the reason the subshell exists must stay documented"


def test_fragments_are_piped_into_the_container_over_stdin_not_argv() -> None:
    body = _sh_function_body("rdc_push_creds")
    # The exec sets a private umask before writing (docker's default 0022
    # would land the fragment at 0644), redirects the host-side fragment
    # file into docker's stdin and lets `cat` write the destination: the
    # value never becomes an argument.
    assert (
        'sh -c "umask 077; cat > \\"\\$HOME/.hostcreds/${name}.env\\"" < "${frag_dir}/${name}.env"'
    ) in body
    # No fragment write may interpolate a file's CONTENT into an argv string.
    for forbidden in ("printf 'https://%s:%s@%s",):
        assert forbidden not in body, (
            f"{forbidden!r} belongs to the git heredoc only, not the fragment path"
        )


def test_every_printed_name_is_revalidated_in_shell_before_becoming_a_path() -> None:
    body = _sh_function_body("rdc_push_creds")
    assert re.search(r"grep -qE '\^\[A-Z\]\[A-Z0-9_\]\*\$'", body), (
        "the name must be re-checked against the anchored [A-Z][A-Z0-9_]* rule"
    )
    assert 'case "$name" in' not in body, (
        "the unanchored glob check must be replaced, not kept beside the grep"
    )


def test_each_written_fragment_is_verified_mode_600_in_the_container() -> None:
    body = _sh_function_body("rdc_push_creds")
    assert "stat -c %a" in body
    assert ".hostcreds/${name}.env" in body
    assert "= 600 ]" in body


def test_store_directory_is_created_idempotently_under_umask_077() -> None:
    body = _sh_function_body("rdc_push_creds")
    assert 'umask 077; mkdir -p "$HOME/.hostcreds"' in body
    assert 'chmod 700 "$HOME/.hostcreds"' in body, (
        "the store directory's 700 mode must be enforced on every push, not only at creation"
    )


def test_git_seeding_is_gated_on_the_manifests_git_hosts() -> None:
    body = _sh_function_body("rdc_push_creds")
    assert "creds-fragments --print-git-hosts" in body
    assert re.search(r'if \[ -n "\$git_hosts" \]; then', body), (
        "the ~/.git-credentials seeding must run only when a git-source entry exists"
    )
    assert "rdc_seed_git_credentials" in body


def test_the_git_seed_is_the_tested_cli_for_every_routed_account() -> None:
    """The seed is `gitcreds` through the CLI, then the origin probe, then the detached check.

    The script no longer writes `credential.helper` itself: the VS Code extension rewrites
    that key in `~/.gitconfig` on every attach, so `gitcreds` puts `store` in
    `~/.config/git/config` instead (pinned by `tests/test_gitcreds.py`).
    """
    body = _sh_function_body("rdc_seed_git_credentials")
    assert 'git-creds-seed --container "$id" --user "$CONTAINER_USER" --host "$host"' in body
    assert "git ls-remote origin" in body
    assert 'git-creds-verify --container "$id" --user "$CONTAINER_USER" --host "$host"' in body
    assert body.index("git-creds-seed") < body.index("git ls-remote origin")
    assert body.index("git ls-remote origin") < body.index("git-creds-verify")


def test_nothing_in_container_sh_writes_the_credential_helper_key() -> None:
    """A `credential.helper` write in `~/.gitconfig` is undone by the next VS Code attach."""
    assert not re.search(r"git config[^\n]*credential\.helper", _container_sh_text())


def test_the_remote_clone_asks_for_the_credential_by_the_whole_url() -> None:
    """The URL carries the repository path, so the machine's per-org username rule applies."""
    assert "printf 'url=%s\\n\\n'" in _sh_function_body("rdc_git_credentials")
    assert 'creds="$(rdc_git_credentials "$url")"' in _sh_function_body(
        "rdc_seed_clone_from_origin"
    )


def test_verify_checks_store_and_fragment_modes() -> None:
    body = _sh_function_body("rdc_verify_container")
    assert 'stat -c %a "$HOME/.hostcreds"' in body
    assert '"$HOME"/.hostcreds/*.env' in body
    assert "= 600 ]" in body
    assert "= 700 ]" in body


def test_verify_checks_the_startup_block_in_both_rc_files() -> None:
    body = _sh_function_body("rdc_verify_container")
    assert _STARTUP_BLOCK_MARKER in body
    assert ".bashrc" in body
    assert ".zshenv" in body


def test_verify_runs_an_interactive_zsh_and_fails_only_on_hostcreds_stderr() -> None:
    body = _sh_function_body("rdc_verify_container")
    assert "zsh -ic 'exit 0'" in body
    assert "grep -q hostcreds" in body


def test_verify_gates_git_on_print_git_hosts_and_aws_on_fragment_presence() -> None:
    body = _sh_function_body("rdc_verify_container")
    assert "creds-fragments --print-git-hosts" in body
    assert re.search(r'if \[ -n "\$git_hosts" \]; then', body)
    assert "git ls-remote origin" in body
    assert "git-creds-verify" in body, "verify must prove every account answers detached"
    # aws: presence of an aws-export fragment detected by variable NAME only
    assert "grep -l AWS_ACCESS_KEY_ID" in body
    assert "aws sts get-caller-identity --output text --no-cli-pager" in body


def test_verify_counts_failures_and_exits_nonzero_on_any() -> None:
    body = _sh_function_body("rdc_verify_container")
    assert "rdc_verify_one" in body
    assert re.search(r'if \[ "\$failures" -gt 0 \]; then', body)
    assert "rd_fail" in body


def test_makefile_delegates_push_creds_and_verify_container_to_container_sh() -> None:
    text = _makefile_text()
    push = re.search(r"^push-creds:\n((?:\t.*\n)+)", text, re.MULTILINE)
    assert push is not None, "no push-creds target in the Makefile"
    assert "$(call CONTAINER_FOR_PROFILE,push-creds)" in push.group(1)
    verify = re.search(r"^verify-container:\n((?:\t.*\n)+)", text, re.MULTILINE)
    assert verify is not None, "no verify-container target in the Makefile"
    assert "$(call CONTAINER_FOR_PROFILE,verify," in verify.group(1)
    assert 'INSTANCE="$(INSTANCE)" $(3) $(CONTAINER_SH) $(1)' in text, (
        "the define both targets call runs the script with the caller's INSTANCE"
    )
    assert "push-git-creds" not in text, "the old target must be replaced, not kept beside"


def test_makefile_creds_init_runs_the_cli_subcommand_on_the_host() -> None:
    text = _makefile_text()
    creds = re.search(r"^creds-init:\n((?:\t.*\n)+)", text, re.MULTILINE)
    assert creds is not None, "no creds-init target in the Makefile"
    recipe = creds.group(1)
    assert "PYTHONPATH=$(PYTHON_SRC_PATH)" in recipe
    assert "python3 -m devcontainer_config.cli creds-init" in recipe
