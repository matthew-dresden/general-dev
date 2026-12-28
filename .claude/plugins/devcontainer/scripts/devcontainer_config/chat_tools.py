"""The auto-approval policy of the VS Code chat tools, derived from the ids VS Code
registers (issue #116).

`chat.tools.eligibleForAutoApproval` is registered by VS Code as an object that maps
a tool id to a boolean, and the workbench looks a tool up as a property of that
value by the tool's full reference name, so a tool named `false` always asks for
approval and a tool the object does not name keeps its default, which is eligible.
An array held there did nothing, because an array has no property a tool is looked
up in; this module exists so the render never names an id by hand again.

The ids are the ones of the release the settings audit was made against,
VS Code 1.151.1, commit `5333c1dd678257d8b3d71cbd683e0923ad2d3d0d`, which is the
commit of the server this container itself carries. They were read from the
release's own declarations, from the manifest of the chat extension the release
ships, and from the manifests of the extensions this container installs. When the
container moves to another release, the ids are re-read from that release's
declarations and manifests and re-recorded here; the derivation refuses a key the
release does not register, so a tool VS Code stops registering cannot linger and a
new one cannot be guessed in.

The rule the policy encodes: a tool must always ask when it starts code running,
changes files, reaches the network, or sets an agent working unattended. Every
other registered tool is a read or local state and stays eligible.

`auto_approval_policy()` computes the object the render holds. The refusal errors
name the id and the release, because a policy that silently drops an id is the
drift this module is here to catch.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

# The release the ids were read at. The version is the one sentence of
# docs/devcontainer.md's audit states once; the commit is the build this
# container's own server carries (`~/.vscode-server/bin/<commit>`).
VSCODE_VERSION = "1.151.1"
VSCODE_COMMIT = "5333c1dd678257d8b3d71cbd683e0923ad2d3d0d"

# The ids the release itself declares for the chat tools it contributes: the
# `VSCODE_CLIENT_TOOL_NAMES` of the release
# (`src/vs/platform/agentHost/common/vscodeClientToolNames.ts`), checked name for
# name against the flattened client-tool list compiled into the server this
# container runs (`out/vs/platform/agentHost/node/agentHostMain.js`), where the two
# agree, plus `rename` from the workbench registration that list does not carry
# (`src/vs/workbench/contrib/chat/browser/tools/renameTool.ts`). `list_browser_pages`
# is left out of this group: it is registered without a reference name, and is held
# in `UNKEYABLE_TOOLS` below.
_CORE_REGISTERED_TOOLS: frozenset[str] = frozenset(
    {
        # Automations
        "listAutomations",
        "configureAutomation",
        "runAutomation",
        "deleteAutomation",
        # Sessions list
        "readSessionsList",
        "organizeSessionsList",
        # Model comparison
        "getComparisonModels",
        "createModelComparison",
        "listModelComparisons",
        "readModelComparison",
        "readAttemptComparison",
        "completeAttemptComparison",
        # Integrated browser
        "openBrowserPage",
        "readPage",
        "screenshotPage",
        "navigatePage",
        "clickElement",
        "typeInPage",
        "hoverElement",
        "dragElement",
        "handleDialog",
        "runPlaywrightCode",
        # Search surfaces
        "toolSearch",
        "codebase",
        "semantic_search",
        "send_remote_message",
        # Chat
        "askQuestions",
        "todo",
        "reviewPlan",
        "runSubagent",
        "artifacts",
        "artifactRules",
        "usages",
        "report_customization_migration",
        # Terminal and tasks
        "runInTerminal",
        "sendToTerminal",
        "getTerminalOutput",
        "killTerminal",
        "terminalLastCommand",
        "terminalSelection",
        "runTask",
        "createAndRunTask",
        "getTaskOutput",
        # Testing, extensions and notebooks
        "runTests",
        "testFailure",
        "extensions",
        "installExtensions",
        "createJupyterNotebook",
        "editNotebook",
        "runNotebookCell",
        "getNotebookSummary",
        "readNotebookCellOutput",
        # Agents window
        "setChatBackground",
        "getThemeColors",
        "screenshotWindow",
        "list_agent_hosts",
        "create_remote_session",
        "get_remote_session",
        "create_dev_container",
        # The workbench registration the client-tool list does not carry
        "rename",
    }
)

# The ids of the chat extension the release ships (`GitHub.copilot-chat`, whose
# manifest is in the release at `extensions/copilot/package.json`). The workbench
# treats that extension as a builtin, so its tools are looked up by the bare
# reference name like the core ones. The six names this manifest shares with the
# client-tool declarations above are the same tools and are held once.
_CHAT_EXTENSION_REGISTERED_TOOLS: frozenset[str] = frozenset(
    {
        "applyPatch",
        "changes",
        "createDirectory",
        "createFile",
        "editFiles",
        "executionSubagent",
        "exploreSubagent",
        "fetch",
        "fileSearch",
        "findTestFiles",
        "githubRepo",
        "githubTextSearch",
        "insertEdit",
        "listDirectory",
        "memory",
        "multiReplaceString",
        "problems",
        "readFile",
        "replaceString",
        "resolveMemoryFileUri",
        "searchSubagent",
        "sessionStoreSql",
        "skill",
        "switchAgent",
        "symbols",
        "textSearch",
        "viewImage",
        "vscodeAPI",
    }
)

# The ids of the extensions this container installs, whose manifests register chat
# tools. An extension tool is looked up by the extension id and the reference name,
# the extension id lowercased (`getToolFullReferenceName`), so these keys carry the
# prefix. Read at ms-python.python 2026.14.0 and ms-azuretools.vscode-containers
# 2.5.3.
_EXTENSION_REGISTERED_TOOLS: frozenset[str] = frozenset(
    {
        "ms-python.python/getPythonEnvironmentInfo",
        "ms-python.python/getPythonExecutableCommand",
        "ms-python.python/installPythonPackage",
        "ms-python.python/configurePythonEnvironment",
        "ms-azuretools.vscode-containers/containerToolsConfig",
    }
)

# Every key the policy of this release may use.
REGISTERED_TOOLS: frozenset[str] = (
    _CORE_REGISTERED_TOOLS
    | _CHAT_EXTENSION_REGISTERED_TOOLS
    | _EXTENSION_REGISTERED_TOOLS
)

# The registered tools this setting cannot restrict, each with the reason. Naming
# one would look like a restriction and do nothing, so the derivation refuses it
# instead of writing an inert key into the render.
UNKEYABLE_TOOLS: dict[str, str] = {
    # The workbench returns eligible for the fetch tool before it reads this
    # object, and the URLs a fetch may open are governed by
    # `chat.tools.urls.autoApprove`, which the render sets.
    "fetch": (
        "VS Code makes the fetch tool eligible before it reads this setting, and "
        "the URLs it may open are governed by chat.tools.urls.autoApprove"
    ),
    # The workbench requires confirmation for this tool in every session, so the
    # setting would change nothing.
    "createAndRunTask": "VS Code requires its confirmation in every session",
    # Registered without a reference name, so the lookup key would be the tool's
    # display name, which is localized text no policy can pin across versions.
    "list_browser_pages": "it is registered without a reference name",
    "create_virtual_environment": (
        "ms-python.python registers it without a reference name, so the lookup "
        "key would be the tool's display name"
    ),
    "selectEnvironment": (
        "ms-python.python registers it without a reference name, so the lookup "
        "key would be the tool's display name"
    ),
    "copilot_readProjectStructure": (
        "the chat extension registers it without a reference name, so the lookup "
        "key would be the tool's display name"
    ),
}

# The policy: every id here must always ask for approval, with the reason it
# belongs to the rule. Every key is held to `REGISTERED_TOOLS` by the derivation
# and by the pins, so an id the release stops registering cannot stay here
# unnoticed.
RISKY_TOOLS: dict[str, str] = {
    # Terminal commands
    "runInTerminal": "it runs a shell command in a terminal",
    "sendToTerminal": "it drives a shell with text",
    "runTask": "it runs a task, which runs commands",
    "runNotebookCell": "it executes notebook code",
    "runTests": "it runs the test executable",
    # File edits
    "rename": "it renames a symbol, which edits files",
    "applyPatch": "it applies a patch to files",
    "createFile": "it creates a file",
    "createDirectory": "it creates directories",
    "insertEdit": "it inserts edits into a file",
    "replaceString": "it edits a file in place",
    "multiReplaceString": "it edits several files in one call",
    "editNotebook": "it edits a notebook on disk",
    "createJupyterNotebook": "it creates a notebook file",
    "create_dev_container": "it writes devcontainer configuration",
    # Network fetches
    "openBrowserPage": "it opens a URL in the browser",
    "navigatePage": "it navigates the browser to a URL",
    "readPage": "it reads the page at a URL",
    "clickElement": "it acts on loaded web content, which can submit data",
    "typeInPage": "it types into loaded web content, which can submit data",
    "handleDialog": "it accepts a dialog of the loaded page",
    "runPlaywrightCode": "it runs arbitrary browser automation",
    "githubRepo": "it fetches a GitHub repository over the network",
    "githubTextSearch": "it searches a GitHub repository over the network",
    # Unattended agency
    "runAutomation": "it runs a configured agent automation now",
    "configureAutomation": "it creates or updates a scheduled automation",
    "send_remote_message": "it drives a remote agent session",
    "installExtensions": "it installs an extension, which ships executable code",
    "executionSubagent": "it launches an execution-focused subagent",
    "memory": "it writes persistent notes that outlive the session",
    # Extension tools of the container
    "ms-python.python/installPythonPackage": (
        "a package install runs its own install code"
    ),
    "ms-python.python/configurePythonEnvironment": (
        "it reconfigures the Python environment"
    ),
}


class ChatToolsPolicyError(ValueError):
    """Raised when the policy the caller asked for is not one the render may hold."""


class UnregisteredChatToolError(ChatToolsPolicyError):
    """Raised for an id the release the ids were read at does not register."""


class UnkeyableChatToolError(ChatToolsPolicyError):
    """Raised for a registered id this setting cannot restrict."""


def auto_approval_policy(
    risky: Mapping[str, str] | None = None,
    registered: Collection[str] | None = None,
    unkeyable: Mapping[str, str] | None = None,
) -> dict[str, bool]:
    """The object `chat.tools.eligibleForAutoApproval` holds: every tool of `risky`
    mapped to the boolean `false`, in sorted order.

    The arguments carry the module's own records as defaults, so a caller gets the
    policy of the recorded release and a test can hand a case in: a key the
    release does not register raises `UnregisteredChatToolError`, and a key the
    setting cannot restrict raises `UnkeyableChatToolError`. Both name the id and
    the release, and nothing is pruned silently: a dropped id would hide the very
    drift the refusal exists to catch.

    Raises:
        ChatToolsPolicyError: if a reason is empty, which would put an
            unreviewable entry into the policy.
        UnkeyableChatToolError: if a key is a tool the setting cannot restrict.
        UnregisteredChatToolError: if a key is not an id of the release.
    """
    policy = RISKY_TOOLS if risky is None else risky
    ids = REGISTERED_TOOLS if registered is None else registered
    restricted = UNKEYABLE_TOOLS if unkeyable is None else unkeyable

    reasonless = sorted(key for key, reason in policy.items() if not reason.strip())
    if reasonless:
        raise ChatToolsPolicyError(
            f"the policy states no reason for {', '.join(reasonless)}, and an "
            "entry without its reason cannot be reviewed"
        )
    inert = sorted(set(policy) & set(restricted))
    if inert:
        raise UnkeyableChatToolError(
            f"chat.tools.eligibleForAutoApproval cannot restrict "
            f"{', '.join(inert)} in the release {VSCODE_VERSION} was read at: "
            f"{restricted[inert[0]]}; naming it would look like a restriction "
            "and do nothing"
        )
    unregistered = sorted(set(policy) - set(ids))
    if unregistered:
        raise UnregisteredChatToolError(
            f"{', '.join(unregistered)} is not an id the release "
            f"{VSCODE_VERSION} registers; re-read that release's declarations "
            "and manifests into REGISTERED_TOOLS and RISKY_TOOLS"
        )
    return {tool: False for tool in sorted(policy)}
