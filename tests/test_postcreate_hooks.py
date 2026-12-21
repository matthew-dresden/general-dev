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

import json
import re
import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from conftest import (
    _function_body,
    _postcreate_text,
    _provisioning_flow_required_steps_prose,
    _provisioning_flow_steps,
)
from devcontainer_config.repo import find_root
from docker_stub import command_timeout
from gd_kit.githooks import HOOK_NAMES, hook_body

_FORGIVING_SUFFIXES: tuple[str, ...] = ("|| true", "|| :", "; true", "2>/dev/null", "> /dev/null")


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
    """The step relies on the script's own failure semantics (Section 7.1), not its own."""
    assert "set -euo pipefail" in _postcreate_text()


def test_postcreate_defines_a_git_hooks_step() -> None:
    """AC-FUNC-001: the postCreate script defines a hook-installation step."""
    assert "install_git_hooks" in _postcreate_text()


def test_git_hooks_step_is_called_from_main() -> None:
    """AC-FUNC-001 / AC-FUNC-002: main() actually invokes the step, not just defines it."""
    assert re.search(r"^\s*install_git_hooks\s*$", _main_body(), re.MULTILINE)


def test_git_hooks_step_invokes_the_host_installation_target() -> None:
    """AC-FUNC-001 / AC-TEST-001: the step runs the same target the host uses."""
    target = _hooks_install_target()
    assert re.search(rf"\bmake\s+{re.escape(target)}\b", _git_hooks_step())


def test_git_hooks_step_uses_the_shared_printers() -> None:
    """AC-FUNC-002 / AC-3.1: reports through log_section / log_section_done, no new printer."""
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
    assert error_idx < install_idx, "the .git guard must reach exit_with_error before installing"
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
    """AC-FUNC-006 / AC-TEST-005: the container renders content from githooks, not a copy."""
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
    assert required_row_count > 0, "no `required` steps found in the provisioning-flow list"

    intro = _provisioning_flow_required_steps_prose()
    enumerated_items = [item for item in intro.split("; ") if item.strip()]
    assert len(enumerated_items) == required_row_count, (
        f"provisioning-flow intro enumerates {len(enumerated_items)} step(s) but "
        f"the list marks {required_row_count} step(s) required"
    )


def test_git_provider_url_fails_with_a_named_error_not_an_unbound_variable() -> None:
    """`set -u` turns a missing shell.env value into a line number, not a remedy.

    `configure_git` reads GIT_PROVIDER_URL straight out of the environment. With it unset
    the script died with "GIT_PROVIDER_URL: unbound variable" and a line number, naming
    neither where the value comes from nor how to supply it -- observed during a real
    container bring-up. The fail-fast standard requires the error to be actionable, which
    the sibling DEFAULT_GIT_BRANCH check already demonstrates. The commit identity is not
    read here: the profile decides it (`tests/test_container_side_removals.py`).
    """
    text = (_repo_root() / ".devcontainer" / ".devcontainer.postcreate.sh").read_text(
        encoding="utf-8"
    )
    section = text[text.index("configure_git() {") : text.index("install_git_hooks() {")]
    assert "GIT_PROVIDER_URL" in section, "GIT_PROVIDER_URL is no longer read here; update this"
    assert "is not set in the environment." in section, (
        "configure_git must name the missing variable and where it comes from, rather than "
        "letting set -u report an unbound variable"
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
            assert suffix not in line, f"{suffix!r} would swallow a non-zero render status"


def test_configure_shell_env_aborts_through_exit_with_error_on_a_render_failure() -> None:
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
        r'startup_marker="\$\(printf[^\n]*startup_block[^\n]*\|\s*head\s+-n\s*1\)"', body
    )


def test_configure_shell_env_guards_the_bash_append_against_a_second_application() -> None:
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


def test_configure_shell_env_guards_the_zsh_append_against_a_second_application() -> None:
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


# ---------------------------------------------------------------------------
# The generic opencode harness (pass 1): the shipped config, the parameterized
# MCP wrappers, the provider toggles, the agent generator and the per-user
# seam. Every assertion is a text- or JSON-level consistency check against the
# committed files, in the same spirit the hooks tests above use: the
# provisioning script is never executed, because it requires a real container
# user and a real npm, and the properties AC-pinned here are properties of the
# committed text.
# ---------------------------------------------------------------------------

_SHIPPED_CONFIG_RELATIVE_PATH = ".devcontainer/opencode.json"
_OPENCODE_DIR_RELATIVE_PATH = ".devcontainer/opencode"

# The seven MCP servers the shipped config defines, exactly. Stripe and
# image-gen are deliberately absent: they are personal to the live host
# config and are documented, never shipped. So is the Google Workspace one:
# the gws CLI has no MCP command and ships no MCP binary, so no entry for it
# could ever start (`test_the_google_workspace_mcp_server_stays_removed`).
_SHIPPED_MCP_NAMES = {
    "playwright",
    "context7",
    "gcp",
    "aws-mcp",
    "azure-devops",
    "azure",
    "github",
}

# The committed wrapper binaries under .devcontainer/opencode/bin/, referenced
# through the ${WORK_DIR} placeholder the postcreate resolves into the
# installed copy (the only shape a committed JSON can carry: the workspace
# root is known only at container runtime).
_WRAPPER_PLACEHOLDER_PREFIX = "${WORK_DIR}/.devcontainer/opencode/bin/"

# Organization-specific literals that must never appear in a committed file:
# the org's SSM prefix and the GitHub App's name. The history-scrub rule
# allows zero occurrences under .devcontainer/, tests/ and shell.env.example.
# Runtime-construction rule: the scrub forbids these tokens in committed
# bytes, so each forbidden token is built at runtime from fragments below
# (the same pattern conftest.py's `_synthetic_account_id` uses).
_ORGANIZATION_LITERALS = (
    "brim" + "capitalgroup",
    "matthew" + "dresden-" + "opencode-" + "mcp",
)

# The provider toggles, validated to 0/1 only by configure_opencode.
_PROVIDER_TOGGLES = ("ZAI_ENABLED", "OPENROUTER_ENABLED")


def _shipped_opencode_config() -> dict[str, Any]:
    """`.devcontainer/opencode.json`, parsed fresh for every call."""
    text = (_repo_root() / _SHIPPED_CONFIG_RELATIVE_PATH).read_text(encoding="utf-8")
    config = json.loads(text)
    assert isinstance(config, dict), "opencode.json is not a JSON object"
    return config


def _configure_opencode_body() -> str:
    """The `configure_opencode` function body from `.devcontainer.postcreate.sh`."""
    return _function_body("configure_opencode")


def _run_project_setup_body() -> str:
    """The `run_project_setup` function body from `.devcontainer.postcreate.sh`."""
    return _function_body("run_project_setup")


def _frontmatter(agent_file: Path) -> str:
    """The YAML frontmatter of a generated agent markdown file.

    The generator renders `---\\n<yaml>\\n---\\n\\n<marker>\\n<body>\\n`;
    splitting on `---` recovers the YAML between the two fences.
    """
    parts = agent_file.read_text(encoding="utf-8").split("---")
    assert len(parts) >= 3, f"{agent_file} has no frontmatter fences"
    return parts[1]


def _agent(root: Path, name: str) -> dict[str, Any]:
    """The parsed frontmatter of the generated agent `name` under `root`'s `agents/` folder.

    Parsed with a real YAML loader, so a frontmatter that is not valid YAML fails here, and the
    assertions read the structure opencode 2 reads: `permissions` is an ordered list of rules.
    """
    path = root / "agents" / f"{name}.md"
    assert path.is_file(), f"the generator wrote no agents/{name}.md"
    data = yaml.safe_load(_frontmatter(path))
    assert isinstance(data, dict), f"{name} frontmatter is not a mapping"
    return data


def _manifest(root: Path) -> dict[str, Any]:
    """The generator's manifest, `lib/generated-agents.json`, under `root`."""
    path = root / "lib" / "generated-agents.json"
    assert path.is_file(), "the generator wrote no lib/generated-agents.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(manifest, dict)
    return manifest


def _rules(agent: Mapping[str, Any], action: str) -> list[tuple[str, str]]:
    """The `(resource, effect)` pairs of the agent's `permissions` for `action`, in order."""
    return [
        (rule["resource"], rule["effect"])
        for rule in agent["permissions"]
        if rule["action"] == action
    ]


# A synthetic installed-config the committed generator is run against. The
# generator reads `ROOT/opencode.json` where ROOT is the installed config's
# directory, so the fixture builds that layout in tmp_path: the committed
# lib/ tree copied in, and this config written as the config the postcreate
# jq-rewrite would produce (toggles on, model matrix applied).
_GENERATOR_SYNTHETIC_DEPTH = 3
_GENERATOR_SYNTHETIC_CONFIG: dict[str, object] = {
    "$schema": "https://opencode.ai/config.json",
    "shell": "zsh",
    "model": "zai-max/glm-5.3",
    "small_model": "zai-max/glm-5.3-flash",
    "experimental": {"subagent_depth": _GENERATOR_SYNTHETIC_DEPTH},
    "provider": {
        "zai-max": {
            "name": "z.ai max coding plan",
            "npm": "@ai-sdk/openai-compatible",
            "options": {"apiKey": "{env:ZAI_API_KEY}"},
            "models": {"glm-5.3": {}, "glm-5.3-flash": {}},
        },
        "openrouter": {
            "name": "openrouter.ai",
            "options": {"apiKey": "{env:OPENROUTER_API_KEY}"},
            "models": {"glm-5.3": {}, "glm-5.3-flash": {}},
        },
    },
}


def _installed_opencode_layout(root: Path, config: Mapping[str, object]) -> None:
    """The installed config folder as `configure_opencode` lays it out, before the generator runs.

    `lib/` and `tests/` are copied whole and `plugins/model-profiles.js` alone, as the postcreate
    does, and `agents/` exists from the start because the generator does not create it.
    """
    source = _repo_root() / _OPENCODE_DIR_RELATIVE_PATH
    root.mkdir()
    shutil.copytree(source / "lib", root / "lib")
    shutil.copytree(source / "tests", root / "tests")
    (root / "plugins").mkdir()
    shutil.copy(source / "plugins" / "model-profiles.js", root / "plugins" / "model-profiles.js")
    (root / "agents").mkdir()
    (root / "opencode.json").write_text(json.dumps(config, indent=2), encoding="utf-8")


def _run_generator(root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["node", str(root / "lib" / "generate-agents.mjs")],
        check=False,
        capture_output=True,
        text=True,
        timeout=command_timeout(),
    )


@pytest.fixture
def generated_agent_run(tmp_path: Path) -> tuple[Path, subprocess.CompletedProcess[str]]:
    """The installed-config tree and the finished run of the committed generator in it.

    The committed `.devcontainer/opencode/lib/generate-agents.mjs` is designed
    to run from the installed copy (`~/.config/opencode`), where its own ROOT
    resolution places agents in `agents/` and the manifest in
    `lib/generated-agents.json`. The fixture rebuilds that layout under
    `tmp_path` from the committed tree and runs the generator for real, so the
    frontmatter contracts below are pinned against the generator's actual
    output, not against a copy of it. It does not judge the run: the test that names the
    generator's contract does.
    """
    root = tmp_path / "opencode-home"
    _installed_opencode_layout(root, _GENERATOR_SYNTHETIC_CONFIG)
    return root, _run_generator(root)


@pytest.fixture
def generated_agent_tree(
    generated_agent_run: tuple[Path, subprocess.CompletedProcess[str]],
) -> Path:
    """The installed-config tree the generator ran in."""
    return generated_agent_run[0]


# --------------------------------------------------------------- shipped config


def test_shipped_config_carries_both_provider_api_key_interpolations() -> None:
    """Both provider blocks ship, each authenticating only through an env
    interpolation; the config itself carries no credential."""
    config = _shipped_opencode_config()
    providers = config["provider"]
    assert set(providers) == {"zai-max", "openrouter"}
    for provider_id, env_name in (
        ("zai-max", "{env:ZAI_API_KEY}"),
        ("openrouter", "{env:OPENROUTER_API_KEY}"),
    ):
        api_key = providers[provider_id]["options"]["apiKey"]
        assert api_key == env_name, (
            f"provider {provider_id!r} ships apiKey {api_key!r}; the committed config "
            "may carry only a {env:...} interpolation, never a credential value"
        )


def test_shipped_config_carries_no_literal_api_key_anywhere() -> None:
    """Every apiKey in the shipped config is a {env:...} interpolation.

    The stronger general form of the per-provider pin above: no provider
    block, known or added later, may ship a literal credential.
    """
    config = _shipped_opencode_config()
    api_keys = [
        block["options"]["apiKey"]
        for block in config["provider"].values()
        if "apiKey" in block.get("options", {})
    ]
    assert api_keys, "no apiKey found in the shipped config; the scan is vacuous"
    for api_key in api_keys:
        assert api_key.startswith("{env:") and api_key.endswith("}"), (
            f"apiKey {api_key!r} is not a {{env:...}} interpolation"
        )


def test_shipped_config_has_no_per_user_or_generated_keys() -> None:
    """The per-user and generated-at-provisioning keys stay out of the shipped file.

    `username` and `default_agent` are per-developer (the seam file or the
    operator sets them); `enabled_providers` is written by the toggles at
    postcreate; the generated agents land as files in the installed agent/
    directory, never as a config key.
    """
    config = _shipped_opencode_config()
    for key in ("username", "default_agent", "enabled_providers", "agent", "agents"):
        assert key not in config, (
            f"{key!r} must not ship in .devcontainer/opencode.json: it is per-user "
            "or resolved at provisioning time, and a shipped value would override it"
        )


def test_shipped_config_model_keys_point_at_zai_max() -> None:
    """model/small_model ship under the zai-max provider, flagship + flash.

    The shipped defaults are the zai-max pair (flagship as the primary model,
    flash as the small model); the postcreate jq rewrite keeps them unchanged
    when zai is enabled and replaces them per the matrix otherwise.
    """
    config = _shipped_opencode_config()
    assert config["model"] == "zai-max/glm-5.3"
    assert config["small_model"] == "zai-max/glm-5.3-flash"


def test_shipped_config_defines_exactly_the_seven_mcp_servers() -> None:
    """The MCP set is exactly the seven shipped servers; nothing dead.

    Stripe and image-gen are excluded by design (they are personal to the
    live host config); a stray entry here would ship a server no container
    can authenticate.
    """
    mcp = _shipped_opencode_config()["mcp"]
    assert set(mcp) == _SHIPPED_MCP_NAMES, (
        f"shipped MCP set is {sorted(mcp)}, expected exactly {sorted(_SHIPPED_MCP_NAMES)}"
    )


# Every spelling of the removed Google Workspace MCP server, built at runtime so that this module
# is not itself a place the server is named: its wrapper script, the environment variables the
# wrapper read, and the phrase the postcreate notice and the documents used for it. The gws CLI
# itself stays (a bundle installs it), so its name and its `~/.config/gws` state are not here.
_GWS = "gw" + "s"
_REMOVED_SERVER_TOKENS = (f"{_GWS}-mcp", f"{_GWS.upper()}_MCP", f"{_GWS} MCP")


def _tracked_text_files() -> list[Path]:
    """Every tracked file that is text, from `git ls-files`; this module is left out."""
    listing = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=_repo_root(),
        capture_output=True,
        check=True,
        timeout=command_timeout(),
    ).stdout
    paths = [_repo_root() / name.decode() for name in listing.split(b"\0") if name]
    return [
        path
        for path in paths
        if path.is_file()
        and not path.is_symlink()
        and path.resolve() != Path(__file__).resolve()
        and b"\0" not in path.read_bytes()[:8192]
    ]


def test_the_google_workspace_mcp_server_stays_removed() -> None:
    """The Google Workspace MCP server cannot start in a container, so nothing names it.

    The gws CLI (`@googleworkspace/cli`) has no `mcp` command and ships no MCP binary, so the
    wrapper that looked for one failed on every start. Neither the config entry nor the wrapper nor
    the postcreate notice about its OAuth state may come back, and no tracked file may name the
    server: a document that still did would describe a server the config does not ship.
    """
    assert _GWS not in _shipped_opencode_config()["mcp"], "the gws entry is back in the config"
    wrapper = _repo_root() / _OPENCODE_DIR_RELATIVE_PATH / "bin" / f"{_GWS}-mcp"
    assert not wrapper.exists(), f"{wrapper.name} is back under .devcontainer/opencode/bin/"
    offenders = {
        str(path.relative_to(_repo_root())): [
            token
            for token in _REMOVED_SERVER_TOKENS
            if token in path.read_text(encoding="utf-8", errors="replace")
        ]
        for path in _tracked_text_files()
    }
    named = {name: tokens for name, tokens in offenders.items() if tokens}
    assert not named, f"tracked files still name the removed Google Workspace server: {named}"


def test_no_gws_notice_is_printed_by_the_credential_probe(tmp_path: Path) -> None:
    """A container with no gws state is told nothing about it: no server reads it."""
    notices = _run_notify_opencode_mcp_credentials(tmp_path, az_installed=False, azure_login=False)

    assert any("gcloud auth login" in notice for notice in notices), "the function ran"
    assert not [n for n in notices if re.search(rf"\b{_GWS}\b", n, re.IGNORECASE)], notices
    assert f".config/{_GWS}" not in _function_body("notify_opencode_mcp_credentials")


@pytest.mark.parametrize(
    "mcp_name",
    ["context7", "github", "azure-devops"],
)
def test_wrapper_backed_mcp_commands_use_the_workspace_placeholder(mcp_name: str) -> None:
    """Every committed-wrapper MCP runs the wrapper under .devcontainer/opencode/bin/.

    The live host config references the host's own bin by absolute path; the
    shipped config cannot know the container's workspace root at commit time,
    so the wrapper-backed entries carry the ${WORK_DIR} placeholder the
    postcreate resolves into the installed copy.
    """
    command = _shipped_opencode_config()["mcp"][mcp_name]["command"]
    assert command[0].startswith(_WRAPPER_PLACEHOLDER_PREFIX), (
        f"{mcp_name} command {command!r} does not reference the committed wrapper "
        f"through the ${'{WORK_DIR}'} placeholder"
    )


def test_shipped_config_gcp_mcp_runs_gwhiz_from_path() -> None:
    """The gcp MCP runs `g-whiz` from PATH (postcreate installs it globally),
    and the aws/azure/playwright entries keep their npx/uvx commands."""
    mcp = _shipped_opencode_config()["mcp"]
    assert mcp["gcp"]["command"] == ["g-whiz"]
    assert mcp["playwright"]["command"][:3] == ["npx", "-y", "@playwright/mcp"]
    assert mcp["azure"]["command"][:3] == ["npx", "-y", "@azure/mcp@latest"]
    assert mcp["aws-mcp"]["command"][:2] == ["uvx", "mcp-proxy-for-aws@1.7.0"]


def test_shipped_config_carries_the_live_runtime_settings() -> None:
    """The runtime settings carried from the live host config stay pinned, spelled as
    opencode 2 spells them (`update`, `snapshots`, `experimental.subagent_depth`).

    Sources, all in `anomalyco/opencode` at v2.6.6: `services/site/src/docs/content/config.mdx`
    (`update`, `snapshots`, `experimental.subagent_depth`) and `migrate-v1.mdx` (which fields keep
    their V1 shape: `shell`, `model`, `formatter`, `tool_output`, `permission`).
    """
    config = _shipped_opencode_config()
    assert config["shell"] == "zsh"
    assert config.get("experimental") == {"subagent_depth": 3}
    assert config["share"] == "disabled"
    assert config.get("update") == "auto"
    assert config.get("snapshots") is True
    assert config["permission"] == {"*": "allow"}
    assert config["formatter"] is True
    assert config["tool_output"] == {"max_lines": 2000, "max_bytes": 51200}
    assert config["compaction"] == {"auto": True, "buffer": 100000}


def test_shipped_config_names_nothing_that_opencode_2_ignores_or_cannot_run() -> None:
    """No key of the shipped config is one opencode 2 drops, warns about or cannot honor.

    `migrate-v1.mdx` ("Accepted but unsupported fields", "Supported fields without direct native
    equivalents") lists them: a top-level `subagent_depth` (it moved under `experimental`),
    `compaction.tail_turns` (retained context is a token budget now), and `lsp` (accepted, but 2.x
    runs no language server, so the setting does nothing). The V1 spellings `autoupdate`,
    `snapshot` and `plugin` are gone with the 2.x names that replace them, and a V1 plugin does not
    run in 2.x (`build/plugins/migrate-v1.mdx`: the loader needs a default export with an `id` and
    a `setup` function), so the three V1-only packages the file used to list are not listed
    either: each of them exports a function or a `server` hook.
    """
    config = _shipped_opencode_config()
    for key in ("subagent_depth", "lsp", "autoupdate", "snapshot", "plugin"):
        assert key not in config, f"{key!r} ships in .devcontainer/opencode.json"
    assert "tail_turns" not in config["compaction"]
    shipped = json.dumps(config)
    for package in (
        "opencode-glm-quota",
        "opencode-cross-session-messaging",
        "opencode-auto-continue",
    ):
        assert package not in shipped, f"{package} is a V1 plugin and cannot load in opencode 2"


def test_shipped_config_carries_model_limits_and_compaction_buffer() -> None:
    """The shipped config carries the per-model verification payload.

    Each shipped model entry mirrors the host config's verified per-model
    context/output limits (and modalities where the host entry carries them);
    the compaction block pins the token buffer. A regression that strips
    `limit` keys or the compaction `buffer` goes red here.
    """
    config = _shipped_opencode_config()
    entries_with_limit = [
        (provider_id, model_id)
        for provider_id, provider in config["provider"].items()
        for model_id, entry in provider.get("models", {}).items()
        if "limit" in entry
    ]
    assert entries_with_limit, (
        "no shipped model entry carries a limit: the verified per-model limits were stripped"
    )
    for provider_id, model_id in entries_with_limit:
        limit = config["provider"][provider_id]["models"][model_id]["limit"]
        assert set(limit) == {"context", "output"}, (
            f"{provider_id}/{model_id} limit {limit!r} must carry exactly context and output"
        )
        assert all(isinstance(value, int) and value > 0 for value in limit.values()), (
            f"{provider_id}/{model_id} limit {limit!r} must carry positive integer values"
        )
    assert config["compaction"].get("buffer") == 100000, (
        "the shipped compaction block must pin buffer=100000 alongside auto"
    )


# ---------------------------------------------------------------- postcreate wiring


def test_configure_opencode_validates_the_provider_toggles() -> None:
    """Both toggles must be 0 or 1; anything else aborts, naming the variable and the build
    that sets it.

    devcontainer.json carries no default (`tests/test_devcontainer_static.py`), so a container that
    was not built from a profile has no toggle, and this refusal is what it meets: it names
    `make build PROFILE=<name>`, the command that sets both, and not a file that no longer does.
    """
    body = _configure_opencode_body()
    for toggle in _PROVIDER_TOGGLES:
        assert toggle in body, f"{toggle} is no longer read by configure_opencode"
    assert "0|1" in body, "the toggle values are not restricted to 0 and 1"
    assert "exit_with_error" in body
    assert "make build PROFILE=<name>" in body, (
        "the refusal must name the command that sets the toggle, so the fix is findable"
    )
    assert "containerEnv" not in body and "host environment" not in body, (
        "the toggles are no longer read from devcontainer.json's containerEnv or the host"
    )


def test_configure_opencode_writes_enabled_providers_and_the_model_matrix() -> None:
    """The jq rewrite resolves the toggles into enabled_providers and the
    model matrix: both on -> zai-max primary pair plus both providers;
    openrouter only -> the openrouter pair; zai only -> the shipped defaults
    unchanged; both off -> the model keys removed entirely."""
    body = _configure_opencode_body()
    assert "enabled_providers" in body
    assert '"zai-max/glm-5.3"' in body and '"zai-max/glm-5.3-flash"' in body
    assert '"openrouter/glm-5.3"' in body and '"openrouter/glm-5.3-flash"' in body
    assert "del(.model)" in body and "del(.small_model)" in body, (
        "the both-off branch must remove the model keys entirely, not leave a "
        "model no enabled provider can serve"
    )


# A synthetic provider surface for the matrix-assertion fixtures below:
# both shipped providers, each defining the pair the toggle matrix writes.
_MATRIX_PROVIDERS: dict[str, dict[str, dict[str, dict[str, object]]]] = {
    "zai-max": {"models": {"glm-5.3": {}, "glm-5.3-flash": {}}},
    "openrouter": {"models": {"glm-5.3": {}, "glm-5.3-flash": {}}},
}


def _configure_opencode_matrix_assertion() -> str:
    """The jq matrix-assertion program `configure_opencode` runs after the
    rewrite, extracted from the script verbatim.

    The unit tests below feed synthetic matrices through this real program
    (jq, the same interpreter the postcreate uses) rather than through a
    Python reimplementation that could drift from the shipped one. The
    extraction is the only copy: the program lives in exactly one
    quoted-heredoc `matrix_assert=` assignment in the script (a heredoc, so the
    jq variables sit in the source unescaped and shellcheck has no single-quoted
    `$` to refuse).
    """
    body = _configure_opencode_body()
    match = re.search(r"matrix_assert=\"\$\(cat <<'JQ'\n(.*?)\nJQ\n\)\"", body, re.DOTALL)
    assert match, (
        "configure_opencode no longer carries the matrix_assert jq program in one "
        "quoted-heredoc assignment; update this extraction"
    )
    return match.group(1)


def _run_matrix_assertion(config: Mapping[str, object]) -> int:
    """Run the extracted assertion against `config` through jq -e, the same
    interpreter and flag the postcreate uses, returning jq's exit code."""
    return subprocess.run(
        ["jq", "-e", _configure_opencode_matrix_assertion()],
        input=json.dumps(config),
        capture_output=True,
        text=True,
        timeout=command_timeout(),
    ).returncode


def test_configure_opencode_aborts_on_a_dangling_model_reference_before_install() -> None:
    """The matrix assertion is wired to exit_with_error and runs before the
    resolved config is installed, so a dangling reference aborts instead of
    installing a config whose default model no enabled provider can serve."""
    body = _configure_opencode_body()
    gate_idx = body.index('jq -e "${matrix_assert}"')
    assert "|| exit_with_error" in body[gate_idx : gate_idx + 300], (
        "the matrix assertion's failure is not wired to exit_with_error"
    )
    install_idx = body.index("install -d")
    assert gate_idx < install_idx, "the matrix assertion must run before the install"


def test_shipped_config_model_keys_resolve_inside_their_provider_blocks() -> None:
    """Shipped-config contract for the matrix assertion: the shipped
    model/small_model pair (the pair the zai-only matrix branch keeps) parses
    as <provider>/<model> against the provider blocks the shipped config
    carries, so the zai-only resolution passes the postcreate's assertion."""
    config = _shipped_opencode_config()
    for key in ("model", "small_model"):
        reference = config[key]
        provider_id, model_id = reference.split("/", 1)
        assert provider_id in config["provider"], (
            f"{key} {reference!r} names provider {provider_id!r}, which the shipped "
            "config does not define"
        )
        assert model_id in config["provider"][provider_id].get("models", {}), (
            f"{key} {reference!r} names model {model_id!r}, which the {provider_id!r} "
            "provider block does not define"
        )


def test_matrix_assertion_passes_every_toggle_matrix_branch() -> None:
    """The real jq assertion accepts every resolved shape the toggle matrix
    can produce: both toggles on, openrouter only, zai only (the shipped
    defaults kept), and both off (the model keys removed entirely)."""
    for enabled_providers, models in (
        (
            ["zai-max", "openrouter"],
            {"model": "zai-max/glm-5.3", "small_model": "zai-max/glm-5.3-flash"},
        ),
        (
            ["openrouter"],
            {"model": "openrouter/glm-5.3", "small_model": "openrouter/glm-5.3-flash"},
        ),
        (
            ["zai-max"],
            {"model": "zai-max/glm-5.3", "small_model": "zai-max/glm-5.3-flash"},
        ),
    ):
        config = {"provider": _MATRIX_PROVIDERS, "enabled_providers": enabled_providers, **models}
        assert _run_matrix_assertion(config) == 0, (
            f"the matrix assertion rejected a valid resolved config: {config}"
        )
    assert _run_matrix_assertion({"provider": _MATRIX_PROVIDERS}) == 0, (
        "the matrix assertion rejected the both-off shape (no model keys)"
    )


def test_matrix_assertion_rejects_a_dangling_model_reference() -> None:
    """The real jq assertion fails with a non-zero status on a dangling
    reference: a provider that is not in enabled_providers, a model its
    provider block does not define, or an id without a provider/model shape.
    jq -e prints the dangling key and id on the failure branch, which the
    postcreate's exit_with_error message carries."""
    enabled = ["zai-max"]
    for model in ("openrouter/glm-5.3", "zai-max/glm-9.9", "glm-5.3"):
        config = {"model": model, "enabled_providers": enabled, "provider": _MATRIX_PROVIDERS}
        assert _run_matrix_assertion(config) != 0, (
            f"the matrix assertion accepted a dangling reference: {model!r}"
        )


def test_configure_opencode_asserts_no_literal_api_key_in_the_resolved_config() -> None:
    """The resolved config is asserted to carry only {env:...} apiKeys before
    it is installed, so a future literal in the shipped file aborts provisioning.

    The assert counts apiKey keys and interpolated ones (the grep pattern
    pins the exact interpolation shape, `"{env:NAME}"` with an uppercase
    name) and requires the counts to match and be non-zero.
    """
    body = _configure_opencode_body()
    assert '"apiKey":' in body
    assert '"{env:[A-Z][A-Z0-9_]*}"' in body, (
        "configure_opencode does not assert that every apiKey is a {env:...} interpolation"
    )


def test_configure_opencode_cmps_the_installed_file_against_expected_bytes() -> None:
    """Install-integrity: the installed file is compared byte-for-byte against
    the post-jq expected bytes (replacing the old single-grep spot check,
    which could not catch truncation or drift between resolution and install)."""
    body = _configure_opencode_body()
    assert re.search(r"\bcmp\s+", body), "configure_opencode does not cmp the installed file"


def test_configure_opencode_installs_and_runs_the_agent_generator() -> None:
    """The committed generator + inputs are copied into the installed config
    and run with node, fail-fast; opencode is left with a full agent set or
    provisioning aborts."""
    body = _configure_opencode_body()
    assert "generate-agents.mjs" in body
    assert re.search(r"\bnode\b", body), "the generator is not run with node"
    gen_idx = body.index("generate-agents.mjs")
    assert "exit_with_error" in body[gen_idx : gen_idx + 400], (
        "a generator failure does not abort provisioning"
    )


def test_configure_opencode_installs_the_latest_two_x_cli_and_checks_it_runs() -> None:
    """The container installs `@opencode/cli@latest`, the 2.x line, and never `opencode-ai`.

    `opencode-ai` stops at 1.19.6 and `@opencode/cli` is where 2.x is published (its README and
    `services/site/src/docs/content/index.mdx` in `anomalyco/opencode` at v2.6.6 install it with
    npm). Its `opencode` bin keeps the command name, so the `--version` check, the aliases and the
    generator stay as they were, and the check still follows the install.
    """
    body = _configure_opencode_body()
    install = re.search(r"npm install --global (\S+)", body)
    assert install is not None, "configure_opencode no longer installs opencode with npm"
    assert install.group(1).rstrip("'\"") == "@opencode/cli@latest", install.group(1)
    assert "opencode-ai" not in _postcreate_text(), "the 1.x package name is still in postcreate"
    assert "npm install --global @opencode/cli@latest failed" in body, (
        "the install failure names the package that failed"
    )
    version_check = body.index("opencode --version")
    assert body.index("@opencode/cli@latest") < version_check, (
        "the version check precedes the install"
    )
    assert "exit_with_error" in body[version_check : version_check + 200], (
        "a binary that does not run no longer aborts provisioning"
    )


def test_configure_opencode_creates_the_two_x_agents_folder() -> None:
    """The generator writes into `agents/`, the folder opencode 2 prefers; `agent/` is the V1 name.

    `migrate-v1.mdx` ("Agent files") says 2.x still discovers `agent/` but prefers `agents/`, and
    the generator now writes the 2.x frontmatter, which is read the same wherever the file is.
    """
    body = _configure_opencode_body()
    assert '"${installed}/agents"' in body, "the installed config has no agents folder created"
    assert '"${installed}/agent"' not in body, "the V1 agent folder is still created"


def test_configure_opencode_notifies_when_mcp_credential_sources_are_absent() -> None:
    """Every MCP whose credential source is missing gets a provisioning-time
    notice naming the documented enable step: github/azure-devops/context7
    (SSM reads), gcp and azure (login state)."""
    assert re.search(
        r"notify_opencode_mcp_credentials\s*$", _configure_opencode_body(), re.MULTILINE
    )
    notify_body = _function_body("notify_opencode_mcp_credentials")
    assert ".config/gcloud" in notify_body, "the gcp login-state check is missing"
    assert ".azure" in notify_body, "the azure login-state check is missing"
    assert "SSM_ORG_PREFIX" in notify_body, "the github/azure-devops SSM source check is missing"
    assert "SSM_CONTEXT7_PREFIX" in notify_body, "the context7 SSM source check is missing"


def test_notify_warns_when_a_provider_toggle_is_on_without_its_key_variable() -> None:
    """A toggle at 1 whose key variable is absent from the environment gets a
    provisioning-time warning naming the toggle, the secret named after that
    variable that the profile has to declare, and the make push-creds remedy. The
    warning rides WARNINGS+= like every other notice here and is never
    fatal: provisioning may legitimately run before the operator pushed the
    credentials."""
    notify_body = _function_body("notify_opencode_mcp_credentials")
    for toggle, key in (
        ("ZAI_ENABLED", "ZAI_API_KEY"),
        ("OPENROUTER_ENABLED", "OPENROUTER_API_KEY"),
    ):
        assert toggle in notify_body, f"the {toggle} toggle is no longer checked for its key"
        assert key in notify_body, f"the {key} key variable is no longer paired with {toggle}"
    assert "make push-creds PROFILE=<name>" in notify_body, (
        "the missing-key warning must name the push-creds remedy with the profile it needs"
    )
    assert "declare ${provider_keys[$i]} in the secrets of the profile" in notify_body, (
        "the missing-key warning must name the secret the profile has to declare"
    )
    assert "exit_with_error" not in notify_body, (
        "the credential notices must stay warnings; a missing key never aborts provisioning"
    )


def test_every_push_creds_remedy_in_the_credential_notices_names_the_profile() -> None:
    """`make push-creds` fails without `PROFILE=`, so a notice that tells the reader to run it
    gives the command whole, with a placeholder the reader fills, in every warning that names it.
    """
    notify_body = _function_body("notify_opencode_mcp_credentials")
    assert re.search(r"make push-creds", notify_body), (
        "the credential notices no longer name the push-creds remedy"
    )
    unqualified = re.findall(r"make push-creds(?! PROFILE=<name>)", notify_body)
    assert not unqualified, (
        f"{len(unqualified)} warning(s) tell the reader to run make push-creds without "
        "PROFILE=<name>, which the target refuses"
    )


def test_configure_opencode_aliases_define_ocd_and_ocdr() -> None:
    """The opencode aliases land in the same interactive-rc shape as ccd/ccdr."""
    body = _function_body("configure_opencode_aliases")
    assert "alias ocd=" in body and "alias ocdr=" in body
    assert "interactive_rcs" in body, "the aliases must land in the same rc files ccd/ccdr use"
    assert re.search(r"^\s*configure_opencode_aliases\s*$", _main_body(), re.MULTILINE)


def test_the_resume_alias_uses_a_flag_the_two_x_cli_has() -> None:
    """`ocdr` continues the last session with `--continue`: the 2.x root command has no `--resume`.

    The 2.x CLI declares `--continue` (alias `-c`, "Continue the last session"), `--session`
    (`-s`) and `--prompt` (`-p`) on the root command
    (`packages/cli/src/commands/commands.ts` in `anomalyco/opencode` at v2.6.6) and no `--resume`.
    """
    body = _function_body("configure_opencode_aliases")
    assert "alias ocdr='opencode --continue'" in body
    assert "--resume" not in body


def test_run_project_setup_sources_the_per_user_seam_file() -> None:
    """After the project script, the gitignored per-user file is sourced in the
    same environment context when present."""
    body = _run_project_setup_body()
    assert "project-setup.local.sh" in body
    seam_idx = body.index(". '${local_setup}'")
    assert re.search(r"if\s+\[\s+-f\s+'\$\{local_setup\}'", body), (
        "the seam file is not sourced behind an existence check"
    )
    project_idx = body.index("bash '${PROJECT_SETUP}'")
    assert seam_idx > project_idx, "the seam must be sourced after the project script"


def test_configure_github_mcp_server_is_installed_by_postcreate() -> None:
    """The github MCP's server binary is downloaded into the user's bin, with
    the version read from the environment (never hardcoded)."""
    body = _function_body("configure_github_mcp_server")
    assert "github-mcp-server" in body
    assert "GITHUB_MCP_SERVER_VERSION" in body, (
        "the release version must come from the environment, not a hardcoded value"
    )
    assert "${USER_BIN}" in body or "USER_BIN" in body
    assert re.search(r"^\s*configure_github_mcp_server\s*$", _main_body(), re.MULTILINE)


def _run_configure_github_mcp_server(
    tmp_path: Path, *, version: str | None
) -> subprocess.CompletedProcess[str]:
    """The real `configure_github_mcp_server`, run in bash with the repository's own shared
    functions, a `USER_BIN` that holds no binary, and `version` as the only thing `shell.env` says
    about the server (None leaves the variable out of the environment)."""
    functions = _repo_root() / ".devcontainer" / "devcontainer-functions.sh"
    export = (
        "unset GITHUB_MCP_SERVER_VERSION"
        if version is None
        else f"export GITHUB_MCP_SERVER_VERSION='{version}'"
    )
    script = "\n".join(
        [
            "set -eo pipefail",
            f"source '{functions}'",
            "WARNINGS=()",
            f"USER_BIN='{tmp_path / 'bin'}'",
            f"configure_github_mcp_server() {{{_function_body('configure_github_mcp_server')}}}",
            "dpkg() { echo 'dpkg was asked, so the download was attempted' >&2; return 1; }",
            export,
            "configure_github_mcp_server",
            'printf "WARNINGS=%s\\n" "${#WARNINGS[@]}"',
            'for warning in "${WARNINGS[@]}"; do printf "WARNING: %s\\n" "$warning"; done',
        ]
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=command_timeout(),
    )


def test_a_shell_env_that_names_no_github_mcp_server_version_skips_the_download(
    tmp_path: Path,
) -> None:
    """shell.env says the MCP values are optional ("a wrapper whose values are absent simply
    fails at first use, and the postcreate prints a provisioning-time notice"), and a container
    built from a profile on a CI runner has the example's shell.env, which names no version. The
    download is skipped and the notice says why, instead of the whole postCreate failing."""
    done = _run_configure_github_mcp_server(tmp_path, version=None)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "dpkg was asked" not in done.stderr, "nothing is downloaded without a version"
    assert "WARNINGS=1" in done.stdout, done.stdout
    notice = next(line for line in done.stdout.splitlines() if line.startswith("WARNING: "))
    assert "github-mcp-server" in notice
    assert "GITHUB_MCP_SERVER_VERSION" in notice, "the notice names the variable that is missing"
    assert not (tmp_path / "bin" / "github-mcp-server").exists()


def test_a_shell_env_that_names_a_github_mcp_server_version_goes_on_to_the_download(
    tmp_path: Path,
) -> None:
    done = _run_configure_github_mcp_server(tmp_path, version="9.9.9")

    assert "dpkg was asked" in done.stderr, "the version is there, so the next step was reached"
    assert "GITHUB_MCP_SERVER_VERSION" not in done.stdout, done.stdout
    assert "SKIPPED" not in done.stdout


def _run_notify_opencode_mcp_credentials(
    tmp_path: Path,
    *,
    az_installed: bool,
    azure_login: bool,
    aws_installed: bool = False,
    aws_region: str | None = None,
) -> list[str]:
    """The warnings the real `notify_opencode_mcp_credentials` collects, run in bash with the
    repository's own shared functions.

    The container user's path holds a stand-in `az` only when `az_installed` and a stand-in `aws`
    only when `aws_installed`, which is how a container built with or without the azure or the aws
    bundle looks to `container_user_has`, and the home holds an `.azure` folder only when
    `azure_login`. `aws_region` is the `AWS_REGION` the build's `shell.env` gave, or None when it
    gave none. It holds no gcloud state, so the function has a notice for that too, which is how
    a case sees that it ran.
    """
    functions = _repo_root() / ".devcontainer" / "devcontainer-functions.sh"
    tools = tmp_path / "tools"
    tools.mkdir()
    for installed, name in ((az_installed, "az"), (aws_installed, "aws")):
        if installed:
            stand_in = tools / name
            stand_in.write_text("#!/bin/sh\n", encoding="utf-8")
            stand_in.chmod(0o755)
    home = tmp_path / "home"
    (home / ".azure" if azure_login else home).mkdir(parents=True)
    region = "unset AWS_REGION" if aws_region is None else f"export AWS_REGION='{aws_region}'"
    script = "\n".join(
        [
            "set -eo pipefail",
            f"source '{functions}'",
            "WARNINGS=()",
            f"USER_HOME='{home}'",
            f"CONTAINER_USER_PATH='{tools}'",
            "unset ZAI_ENABLED OPENROUTER_ENABLED",
            region,
            f"notify() {{{_function_body('notify_opencode_mcp_credentials')}}}",
            "notify",
            'for warning in "${WARNINGS[@]}"; do printf "WARNING: %s\\n" "$warning"; done',
        ]
    )
    done = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        timeout=command_timeout(),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return [line for line in done.stdout.splitlines() if line.startswith("WARNING: ")]


def test_no_azure_login_notice_is_printed_when_the_container_has_no_azure_cli(
    tmp_path: Path,
) -> None:
    """A profile that leaves out the azure bundle builds a container with no `az`, and telling
    that container's user to run `az login` is telling them to run a command that is not there."""
    notices = _run_notify_opencode_mcp_credentials(tmp_path, az_installed=False, azure_login=False)

    assert any("gcloud auth login" in notice for notice in notices), "the function ran"
    assert not [notice for notice in notices if "az login" in notice], notices


def test_the_azure_login_notice_is_printed_when_the_cli_is_there_and_no_login_is(
    tmp_path: Path,
) -> None:
    notices = _run_notify_opencode_mcp_credentials(tmp_path, az_installed=True, azure_login=False)

    assert len([notice for notice in notices if "az login" in notice]) == 1, notices


def test_no_azure_login_notice_is_printed_when_the_cli_is_there_and_a_login_is(
    tmp_path: Path,
) -> None:
    notices = _run_notify_opencode_mcp_credentials(tmp_path, az_installed=True, azure_login=True)

    assert any("gcloud auth login" in notice for notice in notices), "the function ran"
    assert not [notice for notice in notices if "az login" in notice], notices


# The notices of the one probe the aws CLI makes: it is the aws bundle's, so a container can lack
# it for a reason that setting AWS_REGION does not remove.
_PROBE_NOTICE = (
    "WARNING: the github, azure-devops and context7 MCPs' credential sources could not be probed:"
)


@pytest.mark.parametrize("region", [None, "eu-west-1"], ids=["no region", "a region"])
def test_a_container_without_the_aws_cli_is_told_to_add_the_bundle_and_rebuild(
    tmp_path: Path, region: str | None
) -> None:
    """A profile that leaves the aws bundle out builds a container with no `aws`, and setting
    `AWS_REGION` in `shell.env` and rebuilding never gives it one."""
    notices = _run_notify_opencode_mcp_credentials(
        tmp_path, az_installed=False, azure_login=False, aws_installed=False, aws_region=region
    )

    probes = [notice for notice in notices if notice.startswith(_PROBE_NOTICE)]
    assert probes == [
        f"{_PROBE_NOTICE} the aws CLI is not in this container, because the profile does not "
        'select the aws bundle. Enable step: add "aws" to the "bundles" of the profile, then run '
        "'make rebuild PROFILE=<name>'."
    ]
    assert "AWS_REGION" not in probes[0]


def test_a_container_with_the_aws_cli_and_no_region_is_told_to_set_the_region(
    tmp_path: Path,
) -> None:
    notices = _run_notify_opencode_mcp_credentials(
        tmp_path, az_installed=False, azure_login=False, aws_installed=True, aws_region=None
    )

    probes = [notice for notice in notices if notice.startswith(_PROBE_NOTICE)]
    assert probes == [
        f"{_PROBE_NOTICE} AWS_REGION is not set in this build. Enable step: set AWS_REGION in "
        "shell.env and rebuild."
    ]
    assert "bundle" not in probes[0]


def test_a_container_with_the_aws_cli_and_a_region_is_probed_and_says_nothing_about_either(
    tmp_path: Path,
) -> None:
    notices = _run_notify_opencode_mcp_credentials(
        tmp_path,
        az_installed=False,
        azure_login=False,
        aws_installed=True,
        aws_region="eu-west-1",
    )

    assert not [notice for notice in notices if "could not be probed" in notice], notices
    assert any("SSM_ORG_PREFIX is not set" in notice for notice in notices), "the probe ran"


def test_configure_github_mcp_server_asset_name_matches_upstream() -> None:
    """The release asset is named the way upstream names it: a case-sensitive
    `Linux` prefix and `x86_64` where dpkg says `amd64` (`Linux_x86_64.tar.gz`
    / `Linux_arm64.tar.gz`). The former `_linux_${arch}` template built asset
    names no release carries, so curl 404'd and postcreate died on every
    amd64 rebuild."""
    body = _function_body("configure_github_mcp_server")
    assert re.search(r"amd64\)\s*asset_arch=x86_64", body), (
        "dpkg's amd64 must map to upstream's x86_64 asset name"
    )
    assert re.search(r"arm64\)\s*asset_arch=arm64", body), (
        "dpkg's arm64 must pass through to upstream's arm64 asset name"
    )
    assert (
        re.search(
            r"github-mcp-server_Linux_\$\{asset_arch\}\.tar\.gz",
            body,
        )
        is not None
    ), "the tarball URL must be built from the mapped, case-sensitive upstream asset name"
    assert re.search(r"github-mcp-server_\$\{GITHUB_MCP_SERVER_VERSION\}_", body) is None, (
        "upstream names assets without the version; the URL must not interpolate it"
    )
    assert re.search(r"\*\)\s*exit_with_error", body) is not None, (
        "an unknown architecture must still fail loudly"
    )
    assert "linux_${arch}" not in body, (
        "the defunct lowercase linux_${arch} name must not survive anywhere, "
        "error messages included"
    )


def test_configure_github_mcp_server_download_follows_redirects() -> None:
    """The download follows GitHub's release redirect: a release download URL
    302s to the signed asset host, and a no-follow curl still exits 0, so the
    file on disk is the redirect body and the tar step dies on the truncated
    gzip (observed as `gzip: stdin: unexpected end of file` on rebuilds)."""
    body = _function_body("configure_github_mcp_server")
    invocation = re.search(r"curl[^|]*", body)
    assert invocation is not None, "the function must download the release with curl"
    for flag in ("--fail", "--show-error", "--silent", "--location", "--tlsv1.2"):
        assert flag in invocation.group(0), f"the release download must carry {flag}"


# ---------------------------------------------------------------- scrub rule


def _scrub_scoped_files() -> list[Path]:
    """Every file the history-scrub rule covers: .devcontainer/, tests/ and
    shell.env.example.

    This module itself is excluded: it is the scanner, and it must carry the
    literals it scans for (the same reason AC-DOC-003's own grep scans
    exclude their own enforcement mechanism).
    """
    root = _repo_root()
    files = list((root / ".devcontainer").rglob("*")) + list((root / "tests").rglob("*"))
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
    "literal",
    _ORGANIZATION_LITERALS,
    ids=["org-ssm-prefix", "github-app-name"],
)
def test_no_organization_literal_in_committed_files(literal: str) -> None:
    """Zero occurrences of the org's SSM prefix or the GitHub App name in any
    committed file under .devcontainer/, tests/ or shell.env.example: the
    committed tree carries no organization naming."""
    offenders = [
        str(path.relative_to(_repo_root()))
        for path in _scrub_scoped_files()
        if literal in path.read_text(encoding="utf-8", errors="replace")
    ]
    assert not offenders, (
        f"the organization literal {literal!r} appears in committed file(s) {offenders}; "
        "parameterize it (env vars read from shell.env) or strip it"
    )


# ---------------------------------------------------------------- MCP wrappers


@pytest.mark.parametrize(
    "wrapper,required_vars",
    (
        ("github-mcp", ("SSM_ORG_PREFIX", "AWS_REGION", "GITHUB_APP_TARGET")),
        ("azure-devops-mcp", ("SSM_ORG_PREFIX", "AWS_REGION", "ADO_ORG", "ADO_USER")),
        (
            "azure-devops-pat-check",
            ("SSM_ORG_PREFIX", "AWS_REGION", "ADO_ORG", "ADO_USER"),
        ),
        ("context7-mcp", ("SSM_CONTEXT7_PREFIX", "AWS_REGION")),
    ),
)
def test_mcp_wrappers_are_bash_and_parameterized(
    wrapper: str, required_vars: tuple[str, ...]
) -> None:
    """Each committed wrapper is POSIX bash (the container has no zsh at MCP
    spawn time) and reads every organization/infra value from an environment
    variable that fails fast naming shell.env when unset."""
    path = _repo_root() / _OPENCODE_DIR_RELATIVE_PATH / "bin" / wrapper
    assert path.is_file(), f"wrapper {wrapper} is missing"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("#!/usr/bin/env bash"), f"{wrapper} must run under bash"
    for variable in required_vars:
        assert f'"{variable}' in text or f"${{{variable}:" in text, (
            f"{wrapper} does not read {variable} from the environment"
        )
        assert "shell.env" in text, (
            f"{wrapper}'s fail-fast message must name shell.env as where the value is set"
        )


# ---------------------------------------------------------------- generator contract


def test_generator_config_path_points_at_the_installed_config() -> None:
    """The committed generator reads `opencode.json` (the installed,
    toggle-resolved config), not the host's opencode.jsonc."""
    text = (_repo_root() / _OPENCODE_DIR_RELATIVE_PATH / "lib" / "generate-agents.mjs").read_text(
        encoding="utf-8"
    )
    assert 'join(ROOT, "opencode.json")' in text
    assert 'join(ROOT, "opencode.jsonc")' not in text, (
        "the committed generator still reads the host's opencode.jsonc"
    )


def test_generator_writes_the_two_x_agent_files(
    generated_agent_run: tuple[Path, subprocess.CompletedProcess[str]],
) -> None:
    """The generator exits 0 and writes one file per agent into `agents/`, never into `agent/`.

    Two providers, two models each, and the roles build, plan and worker make twelve files.
    """
    root, done = generated_agent_run
    assert done.returncode == 0, done.stdout + done.stderr
    assert not (root / "agent").exists(), "the V1 agent folder is back"
    assert len(list((root / "agents").glob("*.md"))) == 12


def test_generated_agents_use_the_two_x_frontmatter(generated_agent_tree: Path) -> None:
    """Every generated agent carries only fields opencode 2 reads, with ordered `permissions`.

    `services/site/src/docs/content/agents.mdx` (anomalyco/opencode at v2.6.6) lists the fields a
    Markdown agent takes and says the V1 `permission` map, `tools`, `bash` and `task` keys are
    deprecated; `permissions.mdx` defines a rule as `action`, `resource` and `effect` with the
    actions `shell` and `subagent` in place of `bash` and `task`, and says `lsp` is not an action.
    """
    names = sorted(path.stem for path in (generated_agent_tree / "agents").glob("*.md"))
    assert names, "no agent was generated"
    for name in names:
        agent = _agent(generated_agent_tree, name)
        assert set(agent) == {"description", "mode", "model", "permissions"}, (name, sorted(agent))
        assert agent["mode"] in {"primary", "subagent", "all"}, name
        rules = agent["permissions"]
        assert isinstance(rules, list) and rules, f"{name} has no ordered permission rules"
        for rule in rules:
            assert set(rule) == {"action", "resource", "effect"}, (name, rule)
            assert rule["effect"] in {"allow", "ask", "deny"}, (name, rule)
            assert rule["action"] not in {"bash", "task", "lsp", "list"}, (name, rule)


def test_flagship_plan_agent_subagent_rule_allows_both_same_provider_workers(
    generated_agent_tree: Path,
) -> None:
    """A flagship plan agent may launch both same-provider workers (`<provider>-glm-*`), not just
    its own model, and nothing else: the deny-all rule comes first, so the allow wins."""
    for provider in ("zai-max", "openrouter"):
        agent = _agent(generated_agent_tree, f"plan-{provider}-glm-5.3")
        assert _rules(agent, "subagent") == [("*", "deny"), (f"{provider}-glm-*", "allow")], (
            f"plan-{provider}-glm-5.3 does not allow both same-provider workers"
        )


def test_flash_plan_agent_locks_to_its_exact_worker(generated_agent_tree: Path) -> None:
    """A flash plan agent's subagent rule locks to its exact flash worker."""
    for provider in ("zai-max", "openrouter"):
        agent = _agent(generated_agent_tree, f"plan-{provider}-glm-5.3-flash")
        assert _rules(agent, "subagent") == [
            ("*", "deny"),
            (f"{provider}-glm-5.3-flash", "allow"),
        ], f"plan-{provider}-glm-5.3-flash leaks the wildcard subagent rule"


def test_flash_build_driver_delegates_all_work_to_the_flash_worker(
    generated_agent_tree: Path,
) -> None:
    """A flash build driver manages the loop only: its subagent rule allows only
    its flash worker, and its body states the all-work delegation."""
    for provider in ("zai-max", "openrouter"):
        agent = _agent(generated_agent_tree, f"build-{provider}-glm-5.3-flash")
        assert _rules(agent, "subagent") == [("*", "deny"), (f"{provider}-glm-5.3-flash", "allow")]
        path = generated_agent_tree / "agents" / f"build-{provider}-glm-5.3-flash.md"
        body = path.read_text(encoding="utf-8")
        assert "ALWAYS and only delegated" in body, (
            f"build-{provider}-glm-5.3-flash does not carry the all-work delegation contract"
        )


def test_build_agents_carry_no_shell_rule(generated_agent_tree: Path) -> None:
    """Build agents inherit full permissions: their rules are the subagent rules and nothing else,
    so no `shell` (V1 `bash`) rule gates them."""
    for provider in ("zai-max", "openrouter"):
        for model in ("glm-5.3", "glm-5.3-flash"):
            agent = _agent(generated_agent_tree, f"build-{provider}-{model}")
            assert {rule["action"] for rule in agent["permissions"]} == {"subagent"}, (
                f"build-{provider}-{model} carries a rule other than the subagent rules; "
                "build agents must inherit the full permission set"
            )


def test_plan_agents_gate_shell_and_allow_git_grep(generated_agent_tree: Path) -> None:
    """Plan agents deny edits and gate the shell behind `ask` with a read-only allowlist after it,
    so the last matching rule lets an allowlisted command run; the allowlist carries git grep."""
    manifest = _manifest(generated_agent_tree)
    assert "git grep*" in manifest["readOnlyBash"], (
        "the read-only bash allowlist lost the git grep family"
    )
    for provider in ("zai-max", "openrouter"):
        for model in ("glm-5.3", "glm-5.3-flash"):
            agent = _agent(generated_agent_tree, f"plan-{provider}-{model}")
            assert _rules(agent, "edit") == [("*", "deny")]
            shell = _rules(agent, "shell")
            assert shell[0] == ("*", "ask"), f"plan-{provider}-{model} does not gate the shell"
            assert shell[1:] == [(pattern, "allow") for pattern in manifest["readOnlyBash"]]


def test_worker_agents_are_subagents(generated_agent_tree: Path) -> None:
    """Every provider-model pair gets its subagent-mode worker file."""
    for provider in ("zai-max", "openrouter"):
        for model in ("glm-5.3", "glm-5.3-flash"):
            agent = _agent(generated_agent_tree, f"{provider}-{model}")
            assert agent["mode"] == "subagent"
            assert agent["model"] == f"{provider}/{model}"


def test_the_generator_reads_the_depth_from_the_two_x_setting(
    generated_agent_tree: Path, tmp_path: Path
) -> None:
    """The depth in the manifest is `experimental.subagent_depth`; the V1 top-level key is not read.

    opencode 2 ignores a top-level `subagent_depth` with a warning (`migrate-v1.mdx`, "Accepted but
    unsupported fields"), so a generator that read it would build agents for a depth the
    application does not enforce. A config that has only the V1 key fails fast, naming the 2.x one.
    """
    assert _manifest(generated_agent_tree)["depth"] == _GENERATOR_SYNTHETIC_DEPTH
    v1_only = {
        key: value for key, value in _GENERATOR_SYNTHETIC_CONFIG.items() if key != "experimental"
    }
    root = tmp_path / "v1-only"
    _installed_opencode_layout(root, {**v1_only, "subagent_depth": _GENERATOR_SYNTHETIC_DEPTH})
    done = _run_generator(root)
    assert done.returncode != 0
    assert "experimental.subagent_depth" in done.stderr, done.stderr


# ---------------------------------------------------------------- self-test suites


_OPENCODE_SELF_TEST_SUITES = (
    "bash-allowlist.test.mjs",
    "generated-agents.test.mjs",
    "model-profiles.test.mjs",
    "zai-quota-wait.test.mjs",
)


def test_opencode_self_test_suites_are_shipped() -> None:
    """The four self-test suites ship under .devcontainer/opencode/tests/ and
    the bash-allowlist suite carries the git grep fixture."""
    tests_dir = _repo_root() / _OPENCODE_DIR_RELATIVE_PATH / "tests"
    for suite in _OPENCODE_SELF_TEST_SUITES:
        assert (tests_dir / suite).is_file(), f"the {suite} suite is not shipped"
    allowlist = (tests_dir / "bash-allowlist.test.mjs").read_text(encoding="utf-8")
    assert '"git grep -n' in allowlist, (
        "the bash-allowlist suite has no observed-read-only git grep fixture"
    )


@pytest.mark.parametrize("suite", _OPENCODE_SELF_TEST_SUITES)
def test_opencode_self_test_suite_passes_in_the_installed_layout(
    generated_agent_tree: Path, suite: str
) -> None:
    """Each shipped suite exits 0 when node runs it from the installed config folder.

    That is where the postcreate copies it and where its own ROOT resolution points, so this runs
    the suite against the same layout the container has: the generated agents, the manifest, the
    model-profiles plugin and its registry. Nothing else in the repository runs these suites, so
    without this test a change to the plugin or the generator would only fail inside a container.
    """
    done = subprocess.run(
        ["node", f"tests/{suite}"],
        cwd=generated_agent_tree,
        capture_output=True,
        text=True,
        check=False,
        timeout=command_timeout(),
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_model_profiles_plugin_is_an_opencode_2_plugin() -> None:
    """The plugin's default export is a definition with an `id` and a `setup` function, and it
    registers no V1 hook.

    `packages/core/src/plugin/module.ts` in `anomalyco/opencode` at v2.6.6 accepts a plugin module
    only when its `default` export has a string `id` and a `setup` (or `effect`) function, and
    `build/plugins/migrate-v1.mdx` says V1 plugins do not run: `chat.params` and `config` are gone,
    replaced by a model transform. A `.js` file under `plugins/` is discovered without a config
    entry (`plugins.mdx`, "Discover"), so the file needs no package import to load.
    """
    text = (_repo_root() / _OPENCODE_DIR_RELATIVE_PATH / "plugins" / "model-profiles.js").read_text(
        encoding="utf-8"
    )
    assert re.search(r'export default \{\s*id: "[a-z][a-z0-9.-]*"', text), "no default definition"
    assert re.search(r"\bsetup\(", text), "the definition has no setup function"
    assert "ctx.model.transform" in text, "the registry is no longer applied by a model transform"
    for v1 in ('"chat.params"', "chat.params:", "config:", "@opencode-ai/plugin"):
        assert v1 not in text, f"the plugin still carries the V1 hook or package {v1!r}"
