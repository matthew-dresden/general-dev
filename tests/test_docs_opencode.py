"""Pinning tests for `docs/opencode.md`, the opencode documentation.

The doc's contract with its reader is that it states exactly what ships: the
MCP list names the same server set `.devcontainer/opencode.json`'s own `mcp`
block defines, the two absent servers are named as exclusions, the provider
toggles and both provider key variables appear by name, the SSO-or-static
statement is present where the SSM-backed wrappers are documented, and the
per-user seam names both of its files. Deriving the MCP set from the shipped
config means a server added or removed there without a doc edit fails here by
name, the same two-sided discipline `test_readme_references.py` applies to
make targets and skills, and `test_docs_environment_setup.py` applies to
quoted command output.

The doc names no credential value anywhere: these assertions pin names,
paths and one phrased statement, all of which are committed content by
design.

Hermetic: reads files, parses the shipped JSON, runs nothing, and needs no
docker, AWS or network.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from gitignore_check import repo_root
from markdown_blocks import collapse, records, strip_code

_DOC_RELATIVE_PATH = "docs/opencode.md"
_SHIPPED_CONFIG_RELATIVE_PATH = ".devcontainer/opencode.json"

_MCP_SECTION_HEADING = "## The MCP servers"
_EXCLUSIONS_HEADING = "### The exclusions"

# The two provider keys the shipped config interpolates; the doc must carry
# both, in interpolation form, the only form the committed config may carry.
_PROVIDER_KEYS = ("ZAI_API_KEY", "OPENROUTER_API_KEY")

# The two provider toggles the profile sets, through the override a build lays over
# `devcontainer.json`.
_PROVIDER_TOGGLES = ("ZAI_ENABLED", "OPENROUTER_ENABLED")

# The statement the MCP section must carry verbatim (normalized whitespace):
# SSO sessions and static parameter values are both valid behind the three
# SSM-backed wrappers, and only an expiring session needs the refresh chain.
_SSO_OR_STATIC_NEEDLE = "SSO and static keys are both supported"

# The two seam files the per-user section must name, with their committed /
# example paths as the doc carries them.
_SEAM_FILES = (".devcontainer/project-setup.sh", ".devcontainer/project-setup.local.sh")


def _doc_text() -> str:
    return (repo_root() / _DOC_RELATIVE_PATH).read_text(encoding="utf-8")


def _doc_text_normalized() -> str:
    return collapse(_doc_text())


def _section_text(heading: str) -> str:
    """The section starting at `heading`, up to the next heading of any level."""
    text = _doc_text()
    match = re.search(rf"^{re.escape(heading)}\n.*?(?=^#+ |\Z)", text, re.MULTILINE | re.DOTALL)
    assert match, f"{_DOC_RELATIVE_PATH} has no {heading!r} section."
    return match.group(0)


def _shipped_mcp_names() -> set[str]:
    """The MCP server names `.devcontainer/opencode.json`'s `mcp` block defines."""
    config = json.loads((repo_root() / _SHIPPED_CONFIG_RELATIVE_PATH).read_text(encoding="utf-8"))
    names = set(config.get("mcp", {}))
    assert names, f"{_SHIPPED_CONFIG_RELATIVE_PATH} defines no mcp servers; the derivation is stale"
    return names


def _mcp_entries() -> dict[str, str]:
    """Each server entry of the doc's MCP list: its backticked name to its collapsed text.

    The entry is the server's item with its nested `What it does`, credential
    and enable-step cells, which stand where the table's columns once were.
    """
    entries: dict[str, str] = {}
    for record in records(_section_text(_MCP_SECTION_HEADING)):
        name = strip_code(record.first)
        if re.fullmatch(r"[a-z0-9-]+", name) and record.first.startswith("`"):
            entries[name] = " ".join([record.first, *record.fields.values()])
    return entries


def test_the_mcp_list_names_exactly_the_shipped_servers() -> None:
    """The doc's MCP list and the shipped config's `mcp` block agree exactly.

    One side reworded or drifted alone fails by name: a server added to the
    config without a doc entry fails the missing-half assertion, and a doc entry
    for a server the config no longer defines fails the extra-half
    assertion.
    """
    shipped = _shipped_mcp_names()
    documented = set(_mcp_entries())
    assert shipped, f"{_SHIPPED_CONFIG_RELATIVE_PATH} defines no mcp servers"
    assert documented, f"{_DOC_RELATIVE_PATH}'s MCP list parsed no server names"
    missing = sorted(shipped - documented)
    extra = sorted(documented - shipped)
    assert not missing, (
        f"{_DOC_RELATIVE_PATH}'s MCP list omits server(s) {_SHIPPED_CONFIG_RELATIVE_PATH} "
        f"ships: {missing!r}"
    )
    assert not extra, (
        f"{_DOC_RELATIVE_PATH}'s MCP list names server(s) {_SHIPPED_CONFIG_RELATIVE_PATH} "
        f"does not define: {extra!r}"
    )


def test_stripe_and_image_gen_are_named_as_exclusions() -> None:
    """The exclusions section names both absent servers, by name, as absent."""
    section = _section_text(_EXCLUSIONS_HEADING).lower()
    for server in ("stripe", "image-gen"):
        assert server in section, (
            f"{_DOC_RELATIVE_PATH}'s exclusions section does not name {server!r}, which the "
            "shipped config deliberately leaves out; the exclusion and its reason must "
            "be documented, not silent"
        )
    assert "absent" in section, (
        f"{_DOC_RELATIVE_PATH}'s exclusions section does not state that the excluded "
        "servers are absent from the shipped config"
    )


def test_the_toggle_variable_names_are_documented() -> None:
    """Both provider toggle names appear in the doc, and where they come from is said.

    The profile sets them through the override `make build PROFILE=<name>` lays over
    `devcontainer.json`, which carries no default, so a container built any other way refuses to
    provision. The doc names that command, and no longer the host shell or a colon-form default.
    """
    text = _doc_text()
    for toggle in _PROVIDER_TOGGLES:
        assert toggle in text, (
            f"{_DOC_RELATIVE_PATH} does not document the toggle {toggle!r}; the reader "
            "could not disable or enable a provider by name"
        )
    assert "make build PROFILE=<name>" in collapse(text), (
        f"{_DOC_RELATIVE_PATH} does not name the command that sets the toggles"
    )
    assert "${localEnv:" not in text and "host shell" not in text, (
        f"{_DOC_RELATIVE_PATH} still says the toggles are read from the host shell"
    )


def test_both_provider_key_variables_are_documented_in_interpolation_form() -> None:
    """Both provider key variables appear, and each in its `{env:...}` form.

    The interpolation form is the only form the committed config may carry
    (the postcreate asserts it), so the doc naming a key only as a bare
    variable would understate the mechanism the config actually uses.
    """
    text = _doc_text()
    for key in _PROVIDER_KEYS:
        assert key in text, (
            f"{_DOC_RELATIVE_PATH} does not document the provider key variable {key!r}"
        )
        interpolation = "{env:" + key + "}"
        assert interpolation in text, (
            f"{_DOC_RELATIVE_PATH} does not document {key!r} in its interpolation form "
            f"{interpolation!r}, the only form the committed config carries"
        )


def test_the_sso_or_static_statement_is_present() -> None:
    """The MCP section states that SSO and static keys are both supported."""
    section = collapse(_section_text(_MCP_SECTION_HEADING))
    assert _SSO_OR_STATIC_NEEDLE in section, (
        f"{_DOC_RELATIVE_PATH}'s MCP section is missing the SSO-or-static statement "
        f"({_SSO_OR_STATIC_NEEDLE!r}): the SSM-backed wrappers accept whatever the host "
        "CLI resolves, and only an expiring session needs the refresh chain"
    )


# The committed wrapper scripts the shipped config runs MCP servers through,
# and the fail-fast form a wrapper's required-variable check takes (the
# `: "${VAR:?message}"` form, which aborts naming the variable when it is
# unset). The required set is always parsed from the wrappers, never copied.
_WRAPPER_BIN_RELATIVE_PATH = ".devcontainer/opencode/bin"
_WRAPPER_COMMAND_PREFIX = "${WORK_DIR}/.devcontainer/opencode/bin/"
_REQUIRED_VAR_CHECK = r':\s*"\$\{([A-Z][A-Z0-9_]*):\?'


def _wrapper_backed_mcp_names() -> dict[str, str]:
    """Map each MCP the shipped config runs through a committed wrapper to
    its wrapper script name, derived from the config's own command paths."""
    config = json.loads((repo_root() / _SHIPPED_CONFIG_RELATIVE_PATH).read_text(encoding="utf-8"))
    backed: dict[str, str] = {}
    for name, entry in config.get("mcp", {}).items():
        command = entry.get("command", [])
        if command and str(command[0]).startswith(_WRAPPER_COMMAND_PREFIX):
            backed[name] = Path(str(command[0])).name
    assert backed, (
        f"the shipped config defines no wrapper-backed MCP; the {_SHIPPED_CONFIG_RELATIVE_PATH} "
        "command-path derivation is stale"
    )
    return backed


def _mcp_entry_text(name: str) -> str:
    """The doc's MCP list entry for `name`, as one collapsed line of text."""
    entries = _mcp_entries()
    assert name in entries, f"{_DOC_RELATIVE_PATH}'s MCP list has no entry for {name!r}"
    return entries[name]


def _wrapper_required_vars(wrapper: str) -> list[str]:
    """The variables `wrapper` requires at spawn, parsed from its own
    required-variable checks rather than a copied list."""
    path = repo_root() / _WRAPPER_BIN_RELATIVE_PATH / wrapper
    assert path.is_file(), f"the wrapper {wrapper} is missing from {_WRAPPER_BIN_RELATIVE_PATH}"
    text = path.read_text(encoding="utf-8")
    return re.findall(_REQUIRED_VAR_CHECK, text)


def test_wrapper_mcp_entries_document_every_required_wrapper_variable() -> None:
    """Each wrapper-backed MCP's doc entry names every variable its wrapper
    requires.

    The required set is parsed fresh from the wrapper's own fail-fast checks
    in `.devcontainer/opencode/bin/` (the same checks the
    `test_mcp_wrappers_are_bash_and_parameterized` pins in the wrapper
    suite), so a wrapper that renames or adds a required variable without
    the doc entry moving fails here by name. The count guard keeps the check
    from going vacuous if the parse itself stops matching.
    """
    backed = _wrapper_backed_mcp_names()
    checked = 0
    for mcp_name, wrapper in sorted(backed.items()):
        entry = _mcp_entry_text(mcp_name)
        for variable in _wrapper_required_vars(wrapper):
            checked += 1
            assert variable in entry, (
                f"the {mcp_name} MCP's doc entry does not name {variable}, which the "
                f"{wrapper} wrapper requires through its own fail-fast check"
            )
    assert checked > 0, (
        "the required-variable parse matched no wrapper check at all, so the "
        "cross-check ran over nothing"
    )


def test_the_seam_files_are_documented() -> None:
    """Both per-user seam files appear by path in the doc."""
    text = _doc_text()
    for seam in _SEAM_FILES:
        assert seam in text, (
            f"{_DOC_RELATIVE_PATH} does not name the seam file {seam!r}; the per-user "
            "override path would be undocumented"
        )


_COUNT_WORDS = {
    1: "One",
    2: "Two",
    3: "Three",
    4: "Four",
    5: "Five",
    6: "Six",
    7: "Seven",
    8: "Eight",
    9: "Nine",
    10: "Ten",
}


def test_the_mcp_section_and_the_readme_count_the_shipped_servers() -> None:
    """The count in words, in the MCP section's first sentence and in the README, is the number of
    servers the shipped config defines, so a server added or removed moves both."""
    word = _COUNT_WORDS[len(_shipped_mcp_names())]
    assert (
        _section_text(_MCP_SECTION_HEADING).split("\n\n")[1].startswith(f"{word} MCP servers ship")
    ), f"{_DOC_RELATIVE_PATH}'s MCP section does not open with the count {word!r}"
    readme = collapse((repo_root() / "README.md").read_text(encoding="utf-8"))
    assert f"the {word.lower()} shipped MCP servers" in readme


def test_the_doc_installs_the_two_x_package_and_the_continue_alias() -> None:
    """The install line names `@opencode/cli@latest`, never the 1.x `opencode-ai`, and the resume
    alias is `ocdr` for `opencode --continue`, the flag the 2.x CLI has."""
    text = _doc_text_normalized()
    assert "`npm install --global @opencode/cli@latest`" in text
    assert "opencode-ai" not in text
    assert "`ocdr` (`opencode --continue`)" in text
    assert "--resume" not in text


def test_the_doc_names_the_two_x_agent_folder_and_the_depth_setting() -> None:
    """The generated agents are said to land in `~/.config/opencode/agents`, and the depth
    setting is named where opencode 2 reads it, `experimental.subagent_depth`."""
    text = _doc_text_normalized()
    assert "`~/.config/opencode/agents`" in text
    assert "`~/.config/opencode/agent`" not in text
    assert "`experimental.subagent_depth`" in text
