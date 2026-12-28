"""Tests for the container half of git hook installation (spec Section 4.6, AC-4.7).

`.devcontainer/.devcontainer.postcreate.sh` is asserted on as text here, never
executed: the script's very first non-comment lines require a real
`CONTAINER_USER` resolvable through `getent passwd`, which a test run on the
host cannot guarantee, and Section 10.2 says outright that this suite cannot start
docker. What AC-4.7 actually cares about -- that the container installs hooks
through the identical `Makefile` entry point the host uses, so the two
cannot render different content -- is a property of the script's text, not
of running it, so every assertion below is a text-level consistency check.
A live container build, the only way to observe the hooks actually land in
`.git/hooks`, is covered separately by the live suites; this suite does not
attempt one (see the work unit's Approach, "Verification is a consistency
test rather than a live container build").

Nothing here needs the module-body-deferred-import discipline
`tests/test_githooks.py`'s docstring documents: this task's Changes Manifest
touches no Python source file, so the TDD RED gate's stash of this unit's
own production files never touches `devcontainer_config`, the same reasoning
`tests/test_makefile_contract.py` already relies on for its own top-level
`from devcontainer_config.repo import find_root`.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from conftest import (
    _function_body,
    _postcreate_text,
    _provisioning_flow_required_steps_prose,
    _provisioning_flow_steps,
)
from devcontainer_config.repo import find_root
from gd_kit.githooks import HOOK_NAMES, hook_body
from superseded_terms import load_terms

_FORGIVING_SUFFIXES: tuple[str, ...] = (
    "|| true",
    "|| :",
    "; true",
    "2>/dev/null",
    "> /dev/null",
)


def _repo_root() -> Path:
    """The repository root, resolved from this test file's own location."""
    return find_root(Path(__file__).resolve().parent)


def _makefile_text() -> str:
    """The repository root `Makefile`, read fresh for every call."""
    return (_repo_root() / "Makefile").read_text(encoding="utf-8")


def _hooks_install_target() -> str:
    """The `Makefile` target name the host uses to install hooks.

    Parsed rather than hard-coded (AC-TEST-001): a rename of the target in
    the `Makefile` would silently desync a literal repeated here instead of
    failing this test.
    """
    match = re.search(r"^(hooks-install):", _makefile_text(), re.MULTILINE)
    assert match is not None, "no hooks-install target found in Makefile"
    return match.group(1)


def _git_hooks_step() -> str:
    """The `install_git_hooks` function body from `.devcontainer.postcreate.sh`.

    Isolated by name so the fatal-on-failure and workspace-naming assertions
    below examine only the step this task adds, not some unrelated step that
    happens to contain similar text elsewhere in the script. Delegates to
    the shared `conftest._function_body` brace-depth scanner (AC-REPL-001)
    rather than a local regex that stopped at the first line beginning with
    a literal `}`.
    """
    return _function_body("install_git_hooks")


def _main_body() -> str:
    """The `main()` function body from `.devcontainer.postcreate.sh`.

    Isolated so step-order assertions read the actual call sequence rather
    than any incidental ordering of the step functions' own definitions.
    Delegates to the shared `conftest._function_body` brace-depth scanner
    (AC-REPL-001) rather than a local regex that stopped at the first line
    beginning with a literal `}`.
    """
    return _function_body("main")


def test_function_body_includes_text_after_a_nested_brace_group() -> None:
    """AC-CONF-003: proves the brace-depth scanner is correct where the
    superseded first-closing-brace regex was wrong.

    The synthetic function below contains a nested `{ ... }` compound
    command whose own closing brace sits at the start of its own line -- exactly
    the shape the superseded `r"^name\\(\\)\\s*\\{(.*?)^\\}"` pattern (run
    with `re.MULTILINE | re.DOTALL`) matched as if it were the function's
    own closing brace, because that pattern is anchored on '^\\}' (the
    first line that *begins* with '}'), not on the first '{' that opened
    the function actually returning to brace depth zero. A brace-depth
    scan is not fooled: it counts every '{' the nested group opens against
    every '}' it closes, and only stops once the running depth returns to
    zero at the function's actual closing brace, so the text following the
    nested group survives extraction.
    """
    synthetic_script = "outer() {\n  {\necho nested\n}\n  echo after_nested\n}\n"
    body = _function_body("outer", text=synthetic_script)
    assert "echo after_nested" in body, (
        "the scanner stopped at the nested group's own closing brace instead of "
        "scanning to the function's actual closing brace"
    )


def test_postcreate_keeps_set_euo_pipefail() -> None:
    """The step relies on the script's own failure semantics (Section 7.1), not its
    own."""
    assert "set -euo pipefail" in _postcreate_text()


def test_postcreate_defines_a_git_hooks_step() -> None:
    """AC-FUNC-001: the postCreate script defines a hook-installation step."""
    assert "install_git_hooks" in _postcreate_text()


def test_git_hooks_step_is_called_from_main() -> None:
    """AC-FUNC-001 / AC-FUNC-002: main() actually invokes the step, not just defines
    it."""
    assert re.search(r"^\s*install_git_hooks\s*$", _main_body(), re.MULTILINE)


def test_git_hooks_step_invokes_the_host_installation_target() -> None:
    """AC-FUNC-001 / AC-TEST-001: the step runs the same target the host uses."""
    target = _hooks_install_target()
    assert re.search(rf"\bmake\s+{re.escape(target)}\b", _git_hooks_step())


def test_git_hooks_step_uses_the_shared_printers() -> None:
    """AC-FUNC-002 / AC-3.1: reports through log_section / log_section_done, no new
    printer."""
    step = _git_hooks_step()
    assert re.search(r"\blog_section\b", step)
    assert re.search(r"\blog_section_done\b", step)


def test_git_hooks_step_does_not_swallow_a_non_zero_status() -> None:
    """AC-TEST-002: nothing discards the installation command's exit status."""
    step = _git_hooks_step()
    for suffix in _FORGIVING_SUFFIXES:
        assert suffix not in step, f"{suffix!r} would swallow a non-zero status"


def test_git_hooks_step_propagates_the_install_command_failure() -> None:
    """AC-TEST-002: the install command's own failure reaches an explicit handler."""
    step = _git_hooks_step()
    target = _hooks_install_target()
    install_idx = step.index(f"make {target}")
    tail = step[install_idx : install_idx + 200]
    assert "||" in tail, "the install command's failure is not wired to a handler"


def test_git_hooks_step_aborts_through_exit_with_error_naming_the_workspace() -> None:
    """AC-FUNC-003: a failing install names the workspace and the rerun command."""
    step = _git_hooks_step()
    target = _hooks_install_target()
    install_idx = step.index(f"make {target}")
    error_idx = step.index("exit_with_error", install_idx)
    handler = step[error_idx:]
    assert "${WORK_DIR}" in handler
    assert f"make {target}" in handler


def test_git_hooks_step_checks_for_the_git_directory_before_installing() -> None:
    """AC-FUNC-004: no .git directory aborts, naming the resolved workspace path."""
    step = _git_hooks_step()
    target = _hooks_install_target()
    git_dir_check = '"${WORK_DIR}/.git"'
    assert git_dir_check in step
    guard_idx = step.index(git_dir_check)
    install_idx = step.index(f"make {target}")
    assert guard_idx < install_idx, "the .git check must run before the install command"
    error_idx = step.index("exit_with_error", guard_idx)
    assert error_idx < install_idx, (
        "the .git guard must reach exit_with_error before installing"
    )
    handler = step[error_idx:install_idx]
    assert "${WORK_DIR}" in handler


def test_git_hooks_step_restores_container_user_ownership_after_install() -> None:
    """Ownership invariant: postCreate runs as root (sudo, postcreate-wrapper.sh), so
    `make hooks-install` would otherwise leave `.git/hooks/pre-commit` and
    `.git/hooks/pre-push` root-owned inside a workspace that belongs to
    `CONTAINER_USER`. Every other root-side workspace writer in this script
    restores ownership explicitly (`declare_unclaimed_path` chowns
    `.gitmodules`, `configure_repo_detection` chowns `REPOS_PATH`); this step
    must follow the same pattern for the hooks it installs.
    """
    step = _git_hooks_step()
    target = _hooks_install_target()
    install_idx = step.index(f"make {target}")
    chown_idx = step.index("chown", install_idx)
    assert chown_idx > install_idx, "the chown must run after the install command"
    tail = step[chown_idx:]
    assert '"${CONTAINER_USER}:${CONTAINER_USER}"' in tail
    assert ".git/hooks" in tail


def test_postcreate_contains_no_hook_body_text() -> None:
    """AC-FUNC-006 / AC-TEST-005: the container renders content from githooks, not a
    copy."""
    text = _postcreate_text()
    for hook_name in HOOK_NAMES:
        assert hook_body(hook_name, install_target=_hooks_install_target()) not in text


def test_host_and_container_share_one_hook_body_renderer() -> None:
    """AC-TEST-004: the host's target and the container's target are the same one.

    Both the `Makefile`'s `hooks-install` recipe and the container's step
    invoke the identical target name; since that target is the only place
    either installs hooks from -- and it delegates to the kit's own
    `python3 -m gd_kit.githooks install`, which renders content through
    `gd_kit.githooks.hook_body` -- there is exactly one
    renderer either install path can reach.
    """
    target = _hooks_install_target()
    makefile_recipe_match = re.search(
        rf"^{re.escape(target)}:.*\n((?:\t.*\n?)*)", _makefile_text(), re.MULTILINE
    )
    assert makefile_recipe_match is not None
    assert "python3 -m gd_kit.githooks install" in makefile_recipe_match.group(1)
    assert re.search(rf"\bmake\s+{re.escape(target)}\b", _git_hooks_step())


def test_provisioning_flow_list_stays_in_sync_with_mains_step_order() -> None:
    """AC-DOC-001 regression: doc_review once caught this exact drift.

    `main()` calls `configure_git`, then `install_git_hooks`, then
    `configure_repo_detection`; `docs/devcontainer.md`'s provisioning-flow
    list was written to document a hooks-install step between the
    git-settings step and the `.gitmodules` step to match. Pinning both
    orderings here means a future step reordered or added in `main()` with
    no matching list update fails this test instead of surfacing only at
    doc_review time.
    """
    main_body = _main_body()
    git_call_idx = main_body.index("configure_git")
    hooks_call_idx = main_body.index("install_git_hooks")
    repo_detect_call_idx = main_body.index("configure_repo_detection")
    assert git_call_idx < hooks_call_idx < repo_detect_call_idx, (
        "main() no longer calls install_git_hooks between configure_git and "
        "configure_repo_detection"
    )

    steps = [step.first for step in _provisioning_flow_steps()]

    def position(fragment: str) -> int:
        return next(index for index, step in enumerate(steps) if fragment in step)

    git_row_idx = position("git settings and credential helper")
    hooks_row_idx = position("make hooks-install")
    gitmodules_row_idx = position("`.gitmodules` per repository")
    assert git_row_idx < hooks_row_idx < gitmodules_row_idx, (
        "docs/devcontainer.md's provisioning-flow list no longer documents the "
        "hooks-install step between the git-settings and .gitmodules steps"
    )


def test_provisioning_flow_intro_enumerates_every_required_step() -> None:
    """AC-DOC-001 regression: doc_review twice caught this paragraph's claim about
    which steps abort the build drifting from the table's `required` rows --
    once naming the resmon link the lone exception when two steps aborted,
    once claiming "Two steps are the exception" when four did. The fix stopped
    stating a count and instead enumerates the steps the table itself marks
    `required`; this pins that enumeration's length to the table's actual
    `required` row count, so a step gaining or losing `required` without a
    matching prose update fails here instead of at doc_review time again.
    """
    required_row_count = sum(
        step.second.endswith(", required") for step in _provisioning_flow_steps()
    )
    assert required_row_count > 0, (
        "no `required` steps found in the provisioning-flow list"
    )

    intro = _provisioning_flow_required_steps_prose()
    enumerated_items = [item for item in intro.split("; ") if item.strip()]
    assert len(enumerated_items) == required_row_count, (
        f"provisioning-flow intro enumerates {len(enumerated_items)} step(s) but "
        f"the list marks {required_row_count} step(s) required"
    )


def test_git_provider_url_fails_with_a_named_error_not_an_unbound_variable() -> None:
    """`set -u` turns a missing shell.env value into a line number, not a remedy.

    `configure_git` reads GIT_PROVIDER_URL straight out of the environment. With it
    unset the script died with "GIT_PROVIDER_URL: unbound variable" and a line number,
    naming neither where the value comes from nor how to supply it -- observed during a
    real container bring-up. The fail-fast standard requires the error to be actionable,
    which the sibling DEFAULT_GIT_BRANCH check already demonstrates. The commit identity
    is not read here: the profile decides it (`tests/test_container_side_removals.py`).
    """
    text = (_repo_root() / ".devcontainer" / ".devcontainer.postcreate.sh").read_text(
        encoding="utf-8"
    )
    section = text[
        text.index("configure_git() {") : text.index("install_git_hooks() {")
    ]
    assert "GIT_PROVIDER_URL" in section, (
        "GIT_PROVIDER_URL is no longer read here; update this"
    )
    assert "is not set in the environment." in section, (
        "configure_git must name the missing variable and where it comes from, rather "
        "than letting set -u report an unbound variable"
    )
    assert "shell.env" in section, "the error must name where the value comes from"


# ---------------------------------------------------------------------------
# The hostcreds startup block: the shell.env step also renders and appends
# the credential-startup block postCreate wires into both rc files. The
# block is rendered by devcontainer_config (never hand-written into this
# 500-line script), one shell-agnostic render serves both startup files,
# a render failure is fatal through exit_with_error, and the append is
# idempotent under the block's own marker. These tests pin that wiring at
# full strength: the render helper exists and delegates, the append is
# marker-guarded in both files, and nothing swallows a non-zero render.
# ---------------------------------------------------------------------------


def _configure_shell_env_body() -> str:
    """The `configure_shell_env` function body from `.devcontainer.postcreate.sh`.

    Isolated by name, the same pattern this file's `_git_hooks_step` uses,
    so an assertion meant for this step cannot be satisfied by unrelated
    text elsewhere in the script. Delegates to the shared
    `conftest._function_body` brace-depth scanner rather than a local
    regex.
    """
    return _function_body("configure_shell_env")


def test_postcreate_installs_no_uv_tools() -> None:
    """The provisioning flow never installs a tool into the host environment.

    The one `uv tool install` this script ever carried existed to put a
    console script on PATH for a superseded mechanism; postCreate now
    provisions only through devcontainer features and files inside the
    container, so a reintroduced tool install fails here rather than
    resuming silently.
    """
    assert "uv tool install" not in _postcreate_text(), (
        "postCreate must not install tools into the environment; everything "
        "installable belongs to a devcontainer feature"
    )


def test_postcreate_defines_a_render_helper_for_the_hostcreds_block() -> None:
    """The block is rendered by devcontainer_config, never hand-written here."""
    assert "devcontainer_config.cli shell-block" in _postcreate_text()


def test_configure_shell_env_renders_the_startup_block_once() -> None:
    """One shell-agnostic block serves both files, so there is exactly one render."""
    body = _configure_shell_env_body()
    assert len(re.findall(r"render_hostcreds_shell_block\b", body)) == 1


def test_render_helper_takes_no_shell_argument() -> None:
    """The block is the same text for bash and zsh; a shell argument would be dead."""
    body = _function_body("render_hostcreds_shell_block")
    assert "local shell" not in body
    assert '"${DEVCONTAINER_SCRIPTS_DIR}:${GD_KIT_SRC_DIR}"' in body


def test_configure_shell_env_appends_the_block_to_the_bash_startup_file() -> None:
    """The rendered block is written into BASH_RC, beside the shell.env lines."""
    body = _configure_shell_env_body()
    assert re.search(r'startup_block.*>>\s*"\$\{BASH_RC\}"', body, re.DOTALL)


def test_configure_shell_env_appends_the_block_to_the_zsh_environment_file() -> None:
    """The same rendered block is written into ZSH_ENV, beside the shell.env lines."""
    body = _configure_shell_env_body()
    assert re.search(r'startup_block.*>>\s*"\$\{ZSH_ENV\}"', body, re.DOTALL)


def test_configure_shell_env_does_not_swallow_a_render_failure() -> None:
    """Nothing discards the render command's status."""
    body = _configure_shell_env_body()
    for line in body.splitlines():
        if "render_hostcreds_shell_block" not in line:
            continue
        for suffix in _FORGIVING_SUFFIXES:
            assert suffix not in line, (
                f"{suffix!r} would swallow a non-zero render status"
            )


def test_configure_shell_env_aborts_through_exit_with_error_on_a_render_failure() -> (
    None
):
    """A non-zero render is fatal through exit_with_error, not warned about."""
    body = _configure_shell_env_body()
    render_idx = body.index("render_hostcreds_shell_block")
    error_idx = body.index("exit_with_error", render_idx)
    tail = body[render_idx:error_idx]
    assert "||" in tail, "the render's failure is not wired to a handler"
    assert "log_section_skipped" not in body[render_idx : error_idx + 400]


def test_configure_shell_env_reuses_the_shared_printers() -> None:
    """No new error printer is introduced; the existing primitives are reused."""
    body = _configure_shell_env_body()
    assert re.search(r"\bexit_with_error\b", body)
    assert re.search(r"\blog_section_done\b", body)


def test_configure_shell_env_derives_the_marker_from_the_rendered_block() -> None:
    """The guard's marker text is read back out of the rendered block itself
    (its own first line), rather than a second hand-copied literal of
    hostcreds.MARKER that could drift out of sync with the renderer.
    """
    body = _configure_shell_env_body()
    assert re.search(
        r'startup_marker="\$\(printf[^\n]*startup_block[^\n]*\|\s*head\s+-n\s*1\)"',
        body,
    )


def test_configure_shell_env_guards_the_bash_append_against_a_second_application() -> (
    None
):
    """Idempotence: a second configure_shell_env run must not duplicate the
    block in BASH_RC. The append is guarded by a grep for the block's own
    marker line, the same `grep -q ... || <action>` guard style this file
    already uses.
    """
    body = _configure_shell_env_body()
    assert re.search(
        r'grep\s+-qF\s+--\s+"\$\{startup_marker\}"\s+"\$\{BASH_RC\}"\s*\|\|.*startup_block.*>>\s*"\$\{BASH_RC\}"',
        body,
    ), "the bash append is not guarded by a marker grep"


def test_configure_shell_env_guards_the_zsh_append_against_a_second_application() -> (
    None
):
    """Same idempotence guard as the bash case, for ZSH_ENV."""
    body = _configure_shell_env_body()
    assert re.search(
        r'grep\s+-qF\s+--\s+"\$\{startup_marker\}"\s+"\$\{ZSH_ENV\}"\s*\|\|.*startup_block.*>>\s*"\$\{ZSH_ENV\}"',
        body,
    ), "the zsh append is not guarded by a marker grep"


def test_configure_shell_env_renders_the_hostcreds_startup_block() -> None:
    """The startup block configure_shell_env renders is the hostcreds one."""
    body = _configure_shell_env_body()
    assert "render_hostcreds_shell_block" in body
    assert "shellrc" not in body, "the superseded renderer must not linger here"


def _run_project_setup_body() -> str:
    """The `run_project_setup` function body from `.devcontainer.postcreate.sh`."""
    return _function_body("run_project_setup")


def test_run_project_setup_names_no_superseded_interface() -> None:
    """The per-user seam is gone: no identifier the removal listed appears in the
    step, read from the one file that names them so this test spells none of it. The
    setup a developer wants in every container of a profile is the profile's setup
    script, which the push delivers and runs (`docs/profiles.md`, setup)."""
    held = [
        hit for term in load_terms() for hit in term.lines_in(_run_project_setup_body())
    ]

    assert held == []


def test_run_project_setup_still_runs_the_project_script() -> None:
    """The removal took the sourcing branch and left the project script: the step is
    still the place postCreate runs it, as `docs/devcontainer.md` says."""
    body = _run_project_setup_body()

    assert "bash '${PROJECT_SETUP}'" in body
    assert "log_section" in body and "log_section_done" in body


# ---------------------------------------------------------------- scrub rule

# Organization-specific names that must never appear in a committed file: the org's SSM
# prefix and the shape of the name of a private GitHub App, which is the account, one
# word and `-mcp`. The history-scrub rule allows zero occurrences under .devcontainer/,
# tests/ and shell.env.example. Runtime-construction rule: the scrub forbids these
# tokens in committed bytes, so each forbidden token is built at runtime from fragments
# below (the same pattern conftest.py's `_synthetic_account_id` uses), and the App name
# is matched by its shape so that no file holds the name of an App whole.
_APP_NAME_SHAPE = re.compile("matthew" + "dresden-" + "[a-z0-9]+" + "-mcp")
_ORGANIZATION_PATTERNS = (
    re.compile(re.escape("brim" + "capitalgroup")),
    _APP_NAME_SHAPE,
)


def _scrub_scoped_files() -> list[Path]:
    """Every file the history-scrub rule covers: .devcontainer/, tests/ and
    shell.env.example.

    This module itself is excluded: it is the scanner, and it must carry the
    literals it scans for (the same reason AC-DOC-003's own grep scans
    exclude their own enforcement mechanism).
    """
    root = _repo_root()
    files = list((root / ".devcontainer").rglob("*")) + list(
        (root / "tests").rglob("*")
    )
    files.append(root / "shell.env.example")
    return [
        path
        for path in files
        if path.is_file()
        and path.resolve() != Path(__file__).resolve()
        and "__pycache__" not in path.parts
        and ".git" not in path.parts
        and "node_modules" not in path.parts
    ]


@pytest.mark.parametrize(
    "pattern",
    _ORGANIZATION_PATTERNS,
    ids=["org-ssm-prefix", "github-app-name-shape"],
)
def test_no_organization_literal_in_committed_files(pattern: re.Pattern[str]) -> None:
    """Zero occurrences of the org's SSM prefix or of a GitHub App name of the
    shape `<account>-<one word>-mcp` in any committed file under .devcontainer/,
    tests/ or shell.env.example: the committed tree carries no organization
    naming."""
    offenders = [
        str(path.relative_to(_repo_root()))
        for path in _scrub_scoped_files()
        if pattern.search(path.read_text(encoding="utf-8", errors="replace"))
    ]
    assert not offenders, (
        f"the organization pattern {pattern.pattern!r} matches committed file(s) "
        f"{offenders}; "
        "parameterize it (env vars read from shell.env) or strip it"
    )


def test_the_app_name_shape_matches_a_name_of_that_shape_and_nothing_unrelated() -> (
    None
):
    """The rule can fail: a made-up name of the shape is found, and a string that
    is not an App name, or has two words in the middle, is not."""
    made_up = "matthew" + "dresden-" + "foo" + "-mcp"

    assert _APP_NAME_SHAPE.search(f"uses the app {made_up} to log in")
    assert not _APP_NAME_SHAPE.search("the account matthew" + "dresden-" + "mcp")
    assert not _APP_NAME_SHAPE.search("matthew" + "dresden-" + "foo-bar" + "-mcp")
    assert not _APP_NAME_SHAPE.search("some-other-app-mcp")
