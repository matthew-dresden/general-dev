"""`.devcontainer/devcontainer.json` is static: valid on its own and naming nothing from
a variable.

A container is built from the file plus the override `make build PROFILE=<name>` lays
over it (`tests/test_override_config.py`), and what the profile decides is in the
override. The file holds the core features, the ones every container has, and no bundle:
those are the files of `.devcontainer/bundles` (`tests/test_bundles.py`), and the
override installs the ones a profile lists. The file itself names the project, so it has
to agree with the one definition of the project's name
(`devcontainer_config.repo.PROJECT_NAME`, decision D16), and it takes no value from the
machine that builds it: not the folder a checkout sits in, not the id the devcontainer
CLI makes for a folder, not the environment of the host.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from build_support import (
    bundle_features,
    feature_basename,
    static_features,
)
from devcontainer_config import chat_tools, repo
from gd_kit.profile.bundles import BUNDLES, CORE

_CONFIG = Path(__file__).resolve().parents[1] / ".devcontainer" / "devcontainer.json"

# `${localEnv:...}`, `${localWorkspaceFolder}` and `${localWorkspaceFolderBasename}`
# read the machine that builds; `${devcontainerId}` is made from that machine's folder.
# `${containerEnv:...}` reads the container itself and is not one of them.
_HOST_VARIABLE = re.compile(r"\$\{(local\w*|devcontainerId)\b")


def _text() -> str:
    return _CONFIG.read_text(encoding="utf-8")


def _config() -> dict[str, object]:
    document = json.loads(_text())
    assert isinstance(document, dict)
    return {str(key): value for key, value in document.items()}


def _list_of(key: str) -> list[object]:
    value = _config()[key]
    assert isinstance(value, list), f"{key} is not a list: {value!r}"
    return value


def test_the_file_takes_no_value_from_the_machine_that_builds() -> None:
    found = _HOST_VARIABLE.findall(_text())

    assert found == [], (
        f"devcontainer.json reads {sorted(set(found))} from the builder; a name made "
        "from the folder or the host differs between machines, and the container is "
        "then not the same one"
    )


def test_the_workspace_folder_is_the_pinned_projects() -> None:
    assert _config()["workspaceFolder"] == repo.container_workspace(_CONFIG.parent)
    assert _config()["workspaceFolder"] == f"/workspaces/{repo.PROJECT_NAME}"


def test_the_container_is_named_and_labeled_for_the_pinned_project() -> None:
    run_args = _list_of("runArgs")

    assert run_args[run_args.index("--name") + 1] == repo.PROJECT_NAME
    assert (
        run_args[run_args.index("--label") + 1]
        == f"devcontainer.project={repo.PROJECT_NAME}"
    )


def test_the_file_declares_no_mounts() -> None:
    """The two VS Code mounts are per profile (issue #108), so the override composes
    every mount the container gets and the file names none: a mount here would be one
    shared by every profile's container on the engine."""
    assert "mounts" not in _config()


def test_the_file_holds_the_core_features_in_gd_kit_order_and_nothing_else() -> None:
    """The core is what every container has. The bundles a profile adds are the files of
    `.devcontainer/bundles`, and the override of a build puts them in, so a feature that
    stays in this file is installed whatever the profile says."""
    held = [feature_basename(feature_id) for feature_id in static_features()]

    assert held == list(CORE)


@pytest.mark.parametrize("bundle", BUNDLES)
def test_no_feature_of_a_bundle_is_in_the_file(bundle: str) -> None:
    held = set(static_features())

    leaked = sorted(held & set(bundle_features(bundle)))
    assert leaked == [], (
        f"{leaked} belong to the {bundle} bundle, and the file holds the core only"
    )


# ---------------------------------------------------------------------------
# what the core holds of the tools, the extensions and the settings
# ---------------------------------------------------------------------------

# The extensions the core lists itself: the Python extension and what it needs (the
# Docker feature brings the Containers one and the Python extension the environments
# one, and both are wanted, so they are listed and not left to what a feature adds), the
# languages and notes every container works in, Claude Code and the resource monitor.
# The two `-` entries exclude what a feature adds and nothing needs: the autopep8
# extension, which Ruff replaces, and the ESLint extension, which the `node` feature
# adds and the `node` bundle claims back.
_CORE_EXTENSIONS = {
    "-ms-python.autopep8",
    "-dbaeumer.vscode-eslint",
    "ms-python.debugpy",
    "ms-python.python",
    "ms-python.vscode-pylance",
    "ms-python.vscode-python-envs",
    "ms-azuretools.vscode-containers",
    "redhat.vscode-yaml",
    "streetsidesoftware.code-spell-checker",
    "wayou.vscode-todo-highlight",
    "anthropic.claude-code",
    "mutantdino.resourcemonitor",
    "wholroyd.jinja",
}

# What moved out of the core into a bundle, so the core holds none of it.
_MOVED_EXTENSIONS = {
    "aws-scripting-guy.cform",
    "-AmazonWebServices.aws-toolkit-vscode",
    "dbaeumer.vscode-eslint",
    "charliermarsh.ruff",
}
_MOVED_SETTINGS = ("aws.", "eslint.", "[python]", "[typescript]", "[javascript]")


def _vscode() -> dict[str, object]:
    customizations = _config()["customizations"]
    assert isinstance(customizations, dict)
    vscode = customizations["vscode"]
    assert isinstance(vscode, dict)
    return {str(key): value for key, value in vscode.items()}


def _extensions() -> list[str]:
    extensions = _vscode()["extensions"]
    assert isinstance(extensions, list)
    return [str(entry) for entry in extensions]


def _settings() -> dict[str, object]:
    settings = _vscode()["settings"]
    assert isinstance(settings, dict)
    return {str(key): value for key, value in settings.items()}


def test_the_python_feature_has_no_tool_list_because_the_bundles_hold_the_tools() -> (
    None
):
    (python,) = [
        options
        for feature_id, options in static_features().items()
        if feature_basename(feature_id) == "python"
    ]

    assert isinstance(python, dict)
    assert python["installTools"] == "false", (
        "the override turns it on when a bundle adds a tool"
    )
    assert "toolsToInstall" not in python, (
        "the tools are the `pipx` lists of the bundles"
    )


def test_the_core_lists_the_extensions_every_container_needs_and_no_other() -> None:
    extensions = _extensions()

    assert set(extensions) == _CORE_EXTENSIONS
    assert len(extensions) == len(set(extensions)), "an extension is listed once"


def test_no_extension_that_belongs_to_a_bundle_is_listed_in_the_core() -> None:
    assert sorted(set(_extensions()) & _MOVED_EXTENSIONS) == []


def test_no_setting_that_belongs_to_a_bundle_is_in_the_core() -> None:
    settings = _settings()

    moved = sorted(key for key in settings if key.startswith(_MOVED_SETTINGS))
    assert moved == [], f"these settings belong to a bundle: {moved}"


# How the git extension scans the workspace for clones: every level (`-1` is unlimited,
# which is how its scan reads it) and the subfolders, and not the folders that hold
# dependencies.
_GIT_SCAN = {
    "git.repositoryScanMaxDepth": -1,
    "git.autoRepositoryDetection": "subFolders",
}
_GIT_SCAN_SKIPS = ("node_modules", ".venv")
# Names of the folders that hold build output and that a nested repository may sit in or
# be named for. The scan skips a folder by its name alone, so it enters these only while
# the list does not hold them, and a nested repository there must stay visible.
_GIT_SCAN_ENTERS = ("build", "dist", "target")
_SCAN_FOLDERS = "git.repositoryScanIgnoredFolders"
_WORKSPACE_SETTINGS = Path(__file__).resolve().parents[1] / ".vscode" / "settings.json"
# The walk of `configure_repo_detection` that declares each nested clone prunes the
# folders of `DEVCONTAINER_REPO_SCAN_IGNORE`, whose default is a line of the postCreate
# script.
_POSTCREATE = _CONFIG.parent / ".devcontainer.postcreate.sh"
_WALK_PRUNES_DEFAULT = re.compile(
    r'^: "\$\{DEVCONTAINER_REPO_SCAN_IGNORE:=([^}"]+)\}"$', re.MULTILINE
)


def _workspace_settings() -> dict[str, object]:
    """`.vscode/settings.json`, which holds whole-line `//` comments."""
    text = re.sub(
        r"^\s*//.*$", "", _WORKSPACE_SETTINGS.read_text(encoding="utf-8"), flags=re.M
    )
    document = json.loads(text)
    assert isinstance(document, dict)
    return {str(key): value for key, value in document.items()}


def _workspace_scan_folders() -> list[object]:
    folders = _workspace_settings()[_SCAN_FOLDERS]
    assert isinstance(folders, list)
    return folders


def _typed(value: object) -> str:
    """The JSON of a value, which tells `true` from `1` and `50` from `"50"`, unlike
    `==`."""
    return json.dumps(value, sort_keys=True)


@pytest.mark.parametrize(("key", "value"), list(_GIT_SCAN.items()))
def test_the_git_scan_reads_every_level_of_the_workspace_and_its_subfolders(
    key: str, value: object
) -> None:
    settings = _settings()

    assert key in settings, f"the core does not set {key}"
    assert settings[key] == value
    assert type(settings[key]) is type(value)


@pytest.mark.parametrize("folder", _GIT_SCAN_SKIPS)
def test_the_git_scan_skips_the_folders_that_hold_dependencies(folder: str) -> None:
    skipped = _settings()[_SCAN_FOLDERS]

    assert isinstance(skipped, list)
    assert folder in skipped


@pytest.mark.parametrize("folder", _GIT_SCAN_ENTERS)
def test_the_git_scan_enters_a_folder_named_like_a_build_output(folder: str) -> None:
    skipped = _settings()[_SCAN_FOLDERS]

    assert isinstance(skipped, list)
    assert folder not in skipped, (
        f"a nested repository in a folder named {folder} is not found"
    )


@pytest.mark.parametrize("folder", _GIT_SCAN_ENTERS)
def test_the_workspace_settings_enter_a_folder_named_like_a_build_output_too(
    folder: str,
) -> None:
    """The settings of the workspace override those of the container, so a name the list
    of the workspace holds is skipped whatever the container says."""
    assert folder not in _workspace_scan_folders()


def test_every_setting_of_the_workspace_has_the_value_the_container_gives_it() -> None:
    """The workspace overrides the container, so a key that differs is the one a window
    reads, and a key only the workspace holds is one no container sets. Each file
    carries the same values."""
    workspace = _workspace_settings()
    container = _settings()

    assert workspace, f"{_WORKSPACE_SETTINGS.name} sets nothing, so nothing is compared"
    only_workspace = sorted(key for key in workspace if key not in container)
    differ = sorted(
        key
        for key in workspace
        if key in container and _typed(workspace[key]) != _typed(container[key])
    )
    assert only_workspace == [], (
        f"the workspace sets what the container does not: {only_workspace}"
    )
    assert differ == [], (
        f"the workspace and the container give another value to: {differ}"
    )


def test_walk_that_declares_nested_clones_prunes_folders_the_git_scan_skips() -> None:
    """The two halves of one mechanism: the scan finds a clone at window open and the
    walk declares it for what is cloned later, so a folder one skips and the other
    enters hides a clone from one of them."""
    skipped = _settings()[_SCAN_FOLDERS]
    defaults = _WALK_PRUNES_DEFAULT.findall(_POSTCREATE.read_text(encoding="utf-8"))

    assert isinstance(skipped, list)
    assert len(defaults) == 1, (
        f"{_POSTCREATE.name} gives DEVCONTAINER_REPO_SCAN_IGNORE no default"
    )
    pruned = defaults[0].split()
    wanted = [str(folder) for folder in skipped]
    assert sorted(set(pruned) - set(wanted)) == [], (
        "the walk prunes folders the scan enters"
    )
    assert sorted(set(wanted) - set(pruned)) == [], (
        "the scan skips folders the walk enters"
    )
    assert pruned == wanted, "the two lists hold the same names in another order"


# VS Code 1.151.1 registers `chat.mcp.discovery.enabled` as an object with one boolean
# for each place it finds an MCP server in, and no other property, and it migrates a
# boolean to that object. The names are the ones of the registration, so the test does
# not take them from the file.
_MCP_DISCOVERY = "chat.mcp.discovery.enabled"
_MCP_DISCOVERY_SOURCES = (
    "claude-desktop",
    "copilot",
    "windsurf",
    "cursor-global",
    "cursor-workspace",
)

# What the audit of `docs/devcontainer.md` settled against VS Code 1.151.1, as values of
# the registered type. The agent terminal profile is registered as an object with a
# string `path`, and a string is rejected, so the agent terminal would use the default
# profile and not the zsh the value names. The two notifications are registered with the
# choices `off`, `windowNotFocused` and `always`, and `windowNotFocused` is what VS Code
# makes of `true` and is the default. Discovery is off for every source.
_SETTLED_VALUES = {
    "chat.tools.terminal.terminalProfile.linux": {"path": "zsh"},
    "chat.notifyWindowOnConfirmation": "windowNotFocused",
    "chat.notifyWindowOnResponseReceived": "windowNotFocused",
    _MCP_DISCOVERY: dict.fromkeys(_MCP_DISCOVERY_SOURCES, False),
}

# Keys the core held with a value of another type than the one registered, which VS Code
# reads as absent, so they changed nothing and are not set.
# `chat.tools.eligibleForAutoApproval` was one of them while the file held an array; it
# is back in the registered object form, derived from the ids the release registers
# (the pins below), so it is no longer inert and no longer absent.
_INERT_SETTINGS = (
    "chat.mcp.serverSampling",
    "chat.promptFilesRecommendations",
)


@pytest.mark.parametrize(("key", "value"), list(_SETTLED_VALUES.items()))
def test_a_setting_the_audit_settled_has_a_value_of_the_registered_type(
    key: str, value: object
) -> None:
    settings = _settings()

    assert key in settings, f"the core does not set {key}"
    assert settings[key] == value
    assert type(settings[key]) is type(value)


def test_mcp_discovery_is_off_per_source_vs_code_registers_and_names_no_other() -> None:
    """A boolean is not the registered type: VS Code migrates it to the object in every
    window, so the settings of the container would differ from what the window makes of
    them. Each flag is the boolean `false`, which `0` and `null` are not."""
    value = _settings()[_MCP_DISCOVERY]

    assert isinstance(value, dict), (
        f"{_MCP_DISCOVERY} is registered as an object, not {value!r}"
    )
    assert sorted(value) == sorted(_MCP_DISCOVERY_SOURCES)
    assert [flag for flag in value.values() if flag is not False] == []


@pytest.mark.parametrize("key", _INERT_SETTINGS)
def test_a_setting_with_a_value_of_another_type_than_the_registered_one_is_not_set(
    key: str,
) -> None:
    assert key not in _settings(), f"{key} holds a value that VS Code reads as absent"


# ---------------------------------------------------------------------------
# the auto-approval policy of the chat tools, derived from the ids the release
# registers (issue #116)
# ---------------------------------------------------------------------------

# VS Code registers `chat.tools.eligibleForAutoApproval` as an object that maps a
# tool id to a boolean and looks a tool up as a property of the value, so a tool
# named `false` always asks for approval and a tool the object does not name keeps
# its default, which is eligible. The array the file once held did nothing, because
# an array has no property a tool is looked up in. The render holds the output of
# the derivation (`devcontainer_config.chat_tools`), never a hand-listed id.
_CHAT_TOOL_POLICY = "chat.tools.eligibleForAutoApproval"


def _chat_tool_policy() -> dict[Any, Any]:
    """The policy the render holds, after the pin that VS Code registers it as an
    object: an absent key, an array or any other type fails there, which is the
    failure the issue describes."""
    policy = _settings().get(_CHAT_TOOL_POLICY)

    assert isinstance(policy, dict), (
        f"{_CHAT_TOOL_POLICY} is absent or holds {policy!r}, and VS Code registers "
        "it as an object that maps a tool id to a boolean"
    )
    return policy


def test_the_chat_tool_policy_is_present_in_the_registered_object_form() -> None:
    policy = _chat_tool_policy()

    assert policy, "the policy names no tool, so it restricts nothing"
    not_false = sorted(tool for tool, flag in policy.items() if flag is not False)
    assert not_false == [], (
        f"these tools are not pinned to the boolean false: {not_false}"
    )


def test_the_chat_tool_policy_is_the_derivation_of_the_registered_ids() -> None:
    """A hand-listed id would drift from the ids the release registers, which is
    what the array the file once held did."""
    policy = _chat_tool_policy()

    assert policy == chat_tools.auto_approval_policy(), (
        f"{_CHAT_TOOL_POLICY} is not the derivation's output: an id was "
        "hand-listed, or the derivation moved without the render following it"
    )


def test_the_chat_tool_policy_names_each_tool_once_in_sorted_order() -> None:
    policy = _chat_tool_policy()

    assert list(policy) == sorted(policy), "the policy is not in sorted order"


def test_every_tool_the_policy_names_is_registered_by_the_release() -> None:
    """A stale id (a tool VS Code no longer registers) must not linger: every key
    of the render is held to the recorded ids of the release the ids were read
    at, so a leftover is named and refused instead of silently kept."""
    policy = _chat_tool_policy()

    stale = sorted(set(policy) - chat_tools.REGISTERED_TOOLS)
    assert stale == [], (
        f"{stale} are not ids of the release {chat_tools.VSCODE_VERSION} was "
        "read at; re-read that release's declarations and manifests into "
        "the derivation"
    )


@pytest.mark.parametrize("tool", sorted(chat_tools.UNKEYABLE_TOOLS))
def test_the_policy_does_not_name_a_tool_the_setting_cannot_restrict(tool: str) -> None:
    policy = _chat_tool_policy()

    assert tool not in policy, (
        f"naming {tool} would look like a restriction and do nothing: "
        f"{chat_tools.UNKEYABLE_TOOLS[tool]}"
    )


def test_every_risky_tool_the_derivation_holds_is_registered_by_the_release() -> None:
    """The derivation's own data is held to the same rule as the render, so a
    stale id cannot enter the policy through the derivation either."""
    unregistered = sorted(set(chat_tools.RISKY_TOOLS) - chat_tools.REGISTERED_TOOLS)

    assert unregistered == [], (
        f"the derivation names {unregistered}, which the release "
        f"{chat_tools.VSCODE_VERSION} does not register"
    )


@pytest.mark.parametrize(
    "guessed",
    (
        # A Claude Code tool name, the kind of guessed id the issue describes:
        # VS Code registers `readFile`, never `copilot_readFile`.
        "copilot_readFile",
        # A tool of another release: registered there, absent here.
        "someToolOfAFutureRelease",
    ),
)
def test_the_derivation_refuses_an_id_the_release_does_not_register(
    guessed: str,
) -> None:
    with pytest.raises(chat_tools.UnregisteredChatToolError) as raised:
        chat_tools.auto_approval_policy(risky={guessed: "a reason"})

    assert guessed in str(raised.value), "the refusal does not name the id"
    assert chat_tools.VSCODE_VERSION in str(raised.value), (
        "the refusal does not name the release the ids were read at"
    )
    assert guessed not in chat_tools.REGISTERED_TOOLS, (
        f"{guessed} is in the recorded ids, so the case proves nothing"
    )


@pytest.mark.parametrize("tool", sorted(chat_tools.UNKEYABLE_TOOLS))
def test_the_derivation_refuses_an_id_the_setting_cannot_restrict(tool: str) -> None:
    with pytest.raises(chat_tools.UnkeyableChatToolError) as raised:
        chat_tools.auto_approval_policy(risky={tool: chat_tools.UNKEYABLE_TOOLS[tool]})

    assert tool in str(raised.value), "the refusal does not name the tool"
    assert chat_tools.UNKEYABLE_TOOLS[tool] in str(raised.value), (
        "the refusal does not state why the setting cannot restrict the tool"
    )


def test_the_derivation_refuses_an_entry_with_no_reason() -> None:
    """A policy entry whose reason is only white space is unreviewable, and the
    refusal names every such id."""
    with pytest.raises(chat_tools.ChatToolsPolicyError) as raised:
        chat_tools.auto_approval_policy(risky={"firstTool": "  ", "secondTool": "\t"})

    message = str(raised.value)
    assert "no reason for" in message
    assert "firstTool" in message and "secondTool" in message


def test_the_derivation_output_is_sorted_and_pins_every_tool_to_false() -> None:
    policy = chat_tools.auto_approval_policy()

    assert list(policy) == sorted(policy)
    assert set(policy.values()) == {False}


# Keys the audit could not settle and kept until a decision removed them. The telemetry
# level has the application scope, which the machine settings of the container drop, so
# the file could not set it; the completions key is registered by nothing the container
# installs.
_UNSETTLED_SETTINGS = (
    "telemetry.telemetryLevel",
    "github.copilot.editor.enableAutoCompletions",
)


@pytest.mark.parametrize("key", _UNSETTLED_SETTINGS)
def test_a_setting_the_audit_could_not_settle_and_nothing_here_reads_is_not_set(
    key: str,
) -> None:
    assert key not in _settings(), f"the core still sets {key}"
