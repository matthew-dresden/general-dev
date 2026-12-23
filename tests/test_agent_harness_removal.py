"""The container installs no second coding agent, and nothing it needed is left to find.

Release 1 installed a second coding agent in the container from postCreate: its CLI, a committed
configuration with seven MCP servers, four wrapper scripts that read their credentials from
Parameter Store, a generator for its agents and a plugin, a `github-mcp-server` download, the
`g-whiz` MCP server, two aliases, and a notice for each MCP server whose credential source was
missing (`docs/adr/0005-remove-<agent>.md` says what was removed and why). The agent is gone for
now, and what only it used goes with it. What the Claude CLI uses stays: the Claude providers and
their keys, the secrets mechanism, the GitHub CLI and git credential work, and `gcloud`.

The agent's name is written in two parts here, and so is the name of its ADR, so this file is not a
hit of itself. The settings that only its wrappers and installer read are named in full, since no
other file may name them either: the scan over every tracked file skips this module alone.

Three properties keep the removal removed:

- the files and folders of the agent are gone from disk and from git;
- postCreate defines none of its steps and `main` calls none of them;
- no file that provisions the container names the agent or its toggles, and no tracked file
  names a setting that only its wrappers read.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import pytest
from conftest import _function_body, _postcreate_text
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files

_ROOT = find_root(Path(__file__).resolve().parent)
_SELF = "tests/test_agent_harness_removal.py"
_TIMEOUT_ENV_VAR = "AGENT_HARNESS_REMOVAL_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

# The removed agent's name, in two parts so this file does not name it.
_AGENT = "open" + "code"

_REMOVED_PATHS = (
    f".devcontainer/{_AGENT}.json",
    f".devcontainer/{_AGENT}",
    f"docs/{_AGENT}.md",
    f"tests/test_docs_{_AGENT}.py",
)

# The postCreate steps that installed, configured and announced the agent and its MCP servers.
_REMOVED_STEPS = (
    f"configure_{_AGENT}",
    f"notify_{_AGENT}_mcp_credentials",
    f"configure_{_AGENT}_aliases",
    "configure_github_mcp_server",
)

# What only the agent's installer and its wrappers read: the Parameter Store prefixes of the
# organization and of context7, the GitHub App login and the Azure DevOps organization and user
# their wrappers authenticated as, the `github-mcp-server` release the installer downloaded, the
# `g-whiz` server, and the variable that named the agent's configuration.
_REMOVED_SETTINGS = (
    "SSM_ORG_PREFIX",
    "SSM_CONTEXT7_PREFIX",
    "GITHUB_APP_TARGET",
    "ADO_ORG",
    "ADO_USER",
    "GITHUB_MCP_SERVER_VERSION",
    "github-mcp-server",
    "g-whiz",
    f"{_AGENT.upper()}_CONFIG_FILE",
)

# The two provider toggles the profile set for the agent, and the agent itself, which no file that
# provisions the container may name. `remote-docker/README.md` describes the override of a build
# and is the profile section's removal to word.
_REMOVED_NAMES = (_AGENT, "ZAI_ENABLED", "OPENROUTER_ENABLED")
_CONTAINER_FILES = (
    ".devcontainer/.devcontainer.postcreate.sh",
    ".devcontainer/Dockerfile",
    ".devcontainer/devcontainer.json",
    ".devcontainer/project-setup.sh",
    ".devcontainer/project-setup.local.sh.example",
    "shell.env.example",
    "devcontainer-environment-variables.json.example",
)

# The ADR that records the removal lists what was removed, so it names the settings.
_ADR = f"docs/adr/0005-remove-{_AGENT}.md"

# The files that may name the agent, each for the one reason that outlives the removal. Every other
# file may name it only on a line that links the ADR, which is how a document says where to read
# what was removed.
_MAY_NAME_THE_AGENT = {
    _ADR: "the record of the removal",
    "docs/profiles.md": "the refusal of the removed section and the one rule for older roots",
    "packages/gd-kit/src/gd_kit/profile/validate.py": "the message that refuses the section",
    ".claude/plugins/devcontainer/scripts/devcontainer_config/override_config.py": (
        "the one rule for a config root from before the removal"
    ),
    "tests/data/superseded-references.txt": (
        "the comments that say why two variables of the agent may not come back"
    ),
}
_ADR_LINK = f"0005-remove-{_AGENT}.md"


@cache
def _tracked() -> tuple[str, ...]:
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    return tuple(tracked_files(_ROOT, timeout=timeout))


@cache
def _texts() -> tuple[tuple[str, str], ...]:
    """The `(path, text)` of every tracked file that is UTF-8 text, this module and the ADR aside.

    A symlink or a submodule is not a file of this repository and an image holds no name to find,
    so each is passed over.
    """
    texts: list[tuple[str, str]] = []
    for name in _tracked():
        if name in {_SELF, _ADR}:
            continue
        path = _ROOT / name
        if path.is_symlink() or not path.is_file():
            continue
        try:
            texts.append((name, path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    return tuple(texts)


@pytest.mark.parametrize("relative", _REMOVED_PATHS)
def test_the_removed_file_or_folder_is_gone_from_disk_and_from_git(relative: str) -> None:
    assert not (_ROOT / relative).exists(), f"{relative} was removed but is on disk"
    tracked = [name for name in _tracked() if name == relative or name.startswith(f"{relative}/")]
    assert tracked == [], f"{relative} was removed but git tracks {tracked}"


@pytest.mark.parametrize("step", _REMOVED_STEPS)
def test_postcreate_defines_no_removed_step_and_main_calls_none(step: str) -> None:
    assert f"{step}()" not in _postcreate_text(), f"postCreate still defines {step}"
    assert step not in _function_body("main"), f"main still calls {step}"


@pytest.mark.parametrize("setting", _REMOVED_SETTINGS)
def test_no_tracked_file_names_a_setting_only_the_removed_agent_read(setting: str) -> None:
    offenders = sorted(name for name, text in _texts() if setting in text)
    assert offenders == [], f"{setting} was read only by the removed agent; named in {offenders}"


def test_no_tracked_path_names_the_removed_agent_but_its_adr() -> None:
    offenders = [name for name in _tracked() if _AGENT in name.lower() and name != _ADR]
    assert offenders == [], f"a path still names {_AGENT}: {offenders}"


def test_a_file_names_the_removed_agent_only_with_a_reason_or_to_link_its_adr() -> None:
    offenders = [
        f"{name}:{number}: {line.strip()[:80]}"
        for name, text in _texts()
        if name not in _MAY_NAME_THE_AGENT
        for number, line in enumerate(text.splitlines(), start=1)
        if _AGENT in line.lower() and _ADR_LINK not in line
    ]
    assert offenders == [], "a line names the removed agent where nothing says it may:\n" + (
        "\n".join(offenders)
    )


@pytest.mark.parametrize("name", sorted(_MAY_NAME_THE_AGENT))
def test_each_file_that_may_name_the_removed_agent_still_does_and_so_still_needs_the_reason(
    name: str,
) -> None:
    """A file that no longer names the agent is taken off the list, so the list stays short."""
    text = (_ROOT / name).read_text(encoding="utf-8")
    assert _AGENT in text.lower(), f"{name} no longer names {_AGENT}; remove it from the list"


@pytest.mark.parametrize("relative", _CONTAINER_FILES)
@pytest.mark.parametrize("name", _REMOVED_NAMES)
def test_no_file_that_provisions_the_container_names_the_agent_or_its_toggles(
    relative: str, name: str
) -> None:
    text = (_ROOT / relative).read_text(encoding="utf-8")
    assert name.lower() not in text.lower(), f"{relative} still names {name}"
