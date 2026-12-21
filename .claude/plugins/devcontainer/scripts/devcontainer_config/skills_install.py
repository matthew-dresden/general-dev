"""Make-driven skill-surface reporting for the canonical `.agents/skills` home.

The canonical skills home is `.agents/skills/<name>/SKILL.md` (every name
`gd-`-prefixed), and Claude Code installs the released plugin, whose root
manifest names it. This module is the engine behind the `make skills-install`,
`make skills-remove` and `make skills-list` targets: it reports Claude Code's
route to that one home, unwires the link an earlier release made for it, and
prints the one-session load, on the native Mac, with no devcontainer
involvement. Claude Code is the one agent. An earlier release wired the skill
surface of a second agent as well; ADR 0005 records why that agent is gone.

Claude Code has no filesystem route here. A symlink in `~/.claude/skills` is
not read, because Claude Code scans one folder level there and the roster is
a folder of folders, and a plugin that is a folder is not an install: Claude
Code installs this roster from the plugin's release tag, and the way to ask
for that is in docs/skills.md. So the `global` and `project` scopes say so and
change nothing on install, and only the `runtime` scope prints something to
run: a one-session load of this checkout with `--plugin-dir`.

Everything here is a pointer operation, never a copy: removing deletes only a
symlink whose resolved target is inside this repository, and listing reads the
filesystem. A copied skill would be a second source of truth, which is the
failure this roster layout exists to prevent, so no code path writes a
`SKILL.md` anywhere, and none creates a link.

Three scopes, one meaning each:

- `global` -- the user-level skill directory, `~/.claude/skills`. `install`
  writes nothing. `remove` deletes the one symlink named `general-dev-skills`
  that an earlier release created there, and only a link whose resolved target
  is THIS checkout's `.agents/skills`: a non-symlink is refused, and a symlink
  resolving elsewhere is refused, so the user's own skills (aws-secrets,
  google-workspace, onepassword-secrets and anything else) can never be
  deleted by a target aimed at this repository. Sibling entries are never
  touched: every operation addresses exactly the one named path. `list`
  reports that link when it is still there.
- `project` -- the repository itself. Claude Code installs the released
  plugin, so there is nothing to wire. It is reported, and nothing is removed,
  because nothing was wired.
- `runtime` -- no filesystem change at all. `install` prints Claude Code's
  one-shot incantation and nothing else: `claude --plugin-dir <checkout>`,
  which loads this checkout as the plugin for one session through its root
  manifest, printed only when this Claude Code build advertises the flag;
  `claude --help` is read at call time to decide, and a build without it gets
  an explicit unsupported message. The incantation is never executed here:
  this module prints, the operator decides.

Like every module in this package except `cli`, nothing here exits a
process: every refusal raises `SkillsInstallError` and the caller decides.
The unit suite drives this module hermetically through its explicit `root`
and `home` parameters -- there is no `Path.home()` or repository discovery
inside the engine -- so no test patches globals or touches a real home
directory.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from devcontainer_config.hostprobe import HostProbeError, read_positive_seconds

# The symlink name this module owns inside Claude Code's skill directory.
# One name, declared once: `remove` refuses to delete it for a different
# target, so the name doubles as the ownership mark.
SKILL_LINK_NAME: str = "general-dev-skills"

AGENT_CLAUDE: str = "claude"

# The agents the skills targets act on. Claude Code is the only one, and the
# selector stays so that a value for an agent that is gone is refused with the
# accepted one named, never ignored.
AGENTS: tuple[str, ...] = (AGENT_CLAUDE,)

SCOPE_GLOBAL: str = "global"
SCOPE_PROJECT: str = "project"
SCOPE_RUNTIME: str = "runtime"
SCOPES: tuple[str, ...] = (SCOPE_GLOBAL, SCOPE_PROJECT, SCOPE_RUNTIME)

# The released plugin's manifest, at the repository root. Claude Code installs
# a plugin from its git repository with the root as the plugin root, so this
# manifest, and its `skills` field, are what a one-session load of this checkout
# reads.
PLUGIN_MANIFEST_RELATIVE = ".claude-plugin/plugin.json"

# Where docs/skills.md explains how Claude Code gets this roster. Every Claude
# Code message that has nothing to wire points the operator there.
RELEASED_PLUGIN_DOCS = "docs/skills.md#releasing-the-plugin"

# `--plugin-dir` is the one-session load flag the Claude Code runtime
# incantation relies on. Support is decided per invocation by reading
# `claude --help`, never assumed: a build without the flag gets the
# explicit unsupported message instead of an incantation that would fail.
CLAUDE_PLUGIN_DIR_FLAG = "--plugin-dir"
CLAUDE_EXECUTABLE = "claude"

# Bounds the `claude --help` read (a local binary printing and exiting,
# never a network call). Read fresh on every call through
# `hostprobe.read_positive_seconds`, the single shared reader this
# variable's name and default resolve against, per CLAUDE.md's
# no-hardcoded-timeouts rule.
CLAUDE_HELP_TIMEOUT_ENV_VAR = "SKILLS_CLAUDE_HELP_TIMEOUT_SECONDS"
CLAUDE_HELP_TIMEOUT_DEFAULT_SECONDS = 10.0


class SkillsInstallError(RuntimeError):
    """Raised when a skill-surface operation refuses or cannot proceed.

    Every message names the path or value at fault and the remedy, in the
    `ERROR:` house style, so a make-target run fails with an actionable
    line instead of a bare exception.
    """


def canonical_skills_root(root: Path) -> Path:
    """The checkout's canonical, agent-agnostic skills home."""
    return root / ".agents" / "skills"


def global_skills_dir(home: Path, agent: str) -> Path:
    """The user-level skill directory of `agent` under an explicit `home`."""
    _require_agent(agent)
    return home / ".claude" / "skills"


def _unknown_agent_message(agent: str) -> str:
    """The refusal for an agent value outside `AGENTS`, valid set included."""
    return (
        f"ERROR: unknown agent {agent!r}\n"
        f"Valid values: {', '.join(AGENTS)}.\n"
        "Pass AGENT=<value> to the make target or --agent <value> to the cli, then retry."
    )


def _unknown_scope_message(scope: str) -> str:
    """The refusal for a scope value outside `SCOPES`, valid set included."""
    return (
        f"ERROR: unknown scope {scope!r}\n"
        f"Valid values: {', '.join(SCOPES)}.\n"
        "Pass SCOPE=<value> to the make target or --scope <value> to the cli, then retry."
    )


def _require_agent(agent: str) -> None:
    """Fail fast on an agent value outside `AGENTS` before any path is touched."""
    if agent not in AGENTS:
        raise SkillsInstallError(_unknown_agent_message(agent))


def _require_scope(scope: str) -> None:
    """Fail fast on a scope value outside `SCOPES` before any path is touched."""
    if scope not in SCOPES:
        raise SkillsInstallError(_unknown_scope_message(scope))


def _lexists(path: Path) -> bool:
    """Whether `path` names anything at all, a broken symlink included.

    `Path.exists()` follows the link and answers False for a symlink whose
    target is gone; a removal must treat a stale link exactly like a live
    one -- an occupied name to inspect and refuse or accept, never a free
    slot.
    """
    return path.is_symlink() or path.exists()


def _released_plugin_note(scope: str) -> str:
    """What Claude Code gets in place of a wired route: the released plugin, and where to read."""
    return (
        f"{AGENT_CLAUDE} {scope}: not wired by this repository -- Claude Code installs this "
        f"roster from the released plugin; see {RELEASED_PLUGIN_DOCS}"
    )


def _shell_single_quoted(text: str) -> str:
    """`text` quoted for a shell single-quoted word, embedded quotes included.

    The runtime incantation is printed for the operator to paste into a
    shell, so a value containing a single quote (an apostrophe in a
    checkout path, say) must not terminate the word early. The
    `'\''` idiom closes the word, escapes the quote, and reopens it.
    """
    return "'" + text.replace("'", "'\\''") + "'"


def _claude_link(home: Path) -> Path:
    """The `general-dev-skills` entry an earlier release made in Claude Code's skill directory."""
    return global_skills_dir(home, AGENT_CLAUDE) / SKILL_LINK_NAME


def _remove_global(root: Path, home: Path) -> str:
    """The one global-scope removal, deleting only our own link.

    Three refusals protect the operator's own skills: an absent name is
    nothing-to-remove (never created-then-removed), a non-symlink is never
    deleted, and a symlink resolving outside this repository is left
    untouched -- it is someone else's entry, however it came to carry this
    module's link name.
    """
    link = _claude_link(home)
    if not _lexists(link):
        return f"{AGENT_CLAUDE} global: not installed ({link} absent); nothing to remove"
    if not link.is_symlink():
        raise SkillsInstallError(
            f"ERROR: {link} is not a symlink; refusing to delete it\n"
            "remove unwires pointers, never deletes real files or directories."
        )
    resolved = link.resolve()
    if resolved != canonical_skills_root(root).resolve():
        raise SkillsInstallError(
            f"ERROR: {link} resolves to {resolved}, which is not this repository's "
            "skills home\n"
            "remove deletes only links pointing inside this repository; this entry "
            "belongs to something else (a personal skill such as aws-secrets, perhaps) "
            "and is left untouched."
        )
    link.unlink()
    return (
        f"{AGENT_CLAUDE} global: removed {link} (resolved target {resolved}); "
        "canonical home untouched"
    )


def _remove_project() -> str:
    """The project-scope removal note: nothing is wired for the checkout, so nothing goes."""
    return (
        f"{AGENT_CLAUDE} project: nothing is wired by this repository, so nothing was "
        f"removed; Claude Code installs the released plugin (see {RELEASED_PLUGIN_DOCS})"
    )


def _remove_runtime() -> str:
    """The runtime-scope removal note: an incantation leaves no state behind."""
    return (
        f"{AGENT_CLAUDE} runtime: the one-shot incantation changes no filesystem state, "
        f"so there is nothing to remove; `make skills-install SCOPE={SCOPE_RUNTIME} "
        f"AGENT={AGENT_CLAUDE}` prints it again"
    )


def _report_global(root: Path, home: Path) -> str:
    """The global-scope state line: the link an earlier release made, or the released plugin."""
    link = _claude_link(home)
    if not _lexists(link):
        return _released_plugin_note(SCOPE_GLOBAL)
    if not link.is_symlink():
        raise SkillsInstallError(
            f"ERROR: {link} exists and is not a symlink; refusing to report it as "
            "installed\n"
            "Move or delete it by hand if it is genuinely yours, then re-run."
        )
    resolved = link.resolve()
    if resolved != canonical_skills_root(root).resolve():
        raise SkillsInstallError(
            f"ERROR: {link} resolves to {resolved}, not this repository's skills home\n"
            "Something else occupies this module's link name; inspect it by hand "
            "before removing or replacing it."
        )
    return f"{AGENT_CLAUDE} global: installed ({link} -> {resolved})"


def install(root: Path, home: Path, agent: str, scope: str) -> list[str]:
    """What `agent`'s route to the canonical skills home is at `scope`, wiring nothing.

    `global` and `project` say that Claude Code installs the released plugin;
    `runtime` prints the one-shot incantation and touches nothing. `home` is
    part of the signature the three verbs share and is not read here: this
    verb creates no link. Every returned line is a report for the caller to
    print; every refusal raises `SkillsInstallError`.
    """
    _require_scope(scope)
    _require_agent(agent)
    if scope == SCOPE_RUNTIME:
        return [claude_runtime_incantation(root)]
    return [_released_plugin_note(scope)]


def remove(root: Path, home: Path, agent: str, scope: str) -> list[str]:
    """Unwire `agent`'s route to the canonical skills home at `scope`.

    Only `global` deletes anything, and only a symlink resolving inside this
    repository, which is the link an earlier release created for Claude Code;
    `project` and `runtime` report why they leave the filesystem exactly as
    found.
    """
    _require_scope(scope)
    _require_agent(agent)
    if scope == SCOPE_RUNTIME:
        return [_remove_runtime()]
    if scope == SCOPE_PROJECT:
        return [_remove_project()]
    return [_remove_global(root, home)]


def report(root: Path, home: Path, agent: str, scope: str) -> list[str]:
    """The state line for `agent` at `scope`: an earlier release's link, or the released plugin.

    Read-only, like `remove`'s no-op scopes: `runtime` has no persistent
    state to list and says where the incantation is printed instead.
    A name occupied by anything other than our symlink raises rather than
    being silently rendered as an installed state. Claude Code has no wired
    state: its lines say it installs the released plugin, and the global one
    reports the link an earlier release created if it is still there.
    """
    _require_scope(scope)
    _require_agent(agent)
    if scope == SCOPE_RUNTIME:
        return [
            f"{AGENT_CLAUDE} runtime: no persistent state; `make skills-install "
            f"SCOPE={SCOPE_RUNTIME} AGENT={AGENT_CLAUDE}` prints the one-shot incantation"
        ]
    if scope == SCOPE_PROJECT:
        return [_released_plugin_note(SCOPE_PROJECT)]
    return [_report_global(root, home)]


def _read_claude_help() -> str:
    """The live `claude --help` text, bounded by an env-configurable timeout.

    The one subprocess in this module, read only on the runtime-claude path
    when the caller supplies no help text: support for the `--plugin-dir`
    one-shot is decided against the installed build, never assumed from a
    version string. A missing binary or a timeout is a refusal naming the
    remedy, not a silent fallback to another route.
    """
    timeout = _claude_help_timeout_seconds()
    try:
        completed = subprocess.run(
            [CLAUDE_EXECUTABLE, "--help"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise SkillsInstallError(
            f"ERROR: {CLAUDE_EXECUTABLE} is not on PATH\n"
            "The runtime scope decides Claude Code one-shot support by reading "
            f"'{CLAUDE_EXECUTABLE} --help', which needs the binary.\n"
            "Install Claude Code and ensure it is on PATH, then retry."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise SkillsInstallError(
            f"ERROR: '{CLAUDE_EXECUTABLE} --help' did not answer within {timeout:g}s\n"
            f"This module bounds the help read via {CLAUDE_HELP_TIMEOUT_ENV_VAR}.\n"
            "Investigate why the Claude Code binary is slow to start, or raise "
            f"{CLAUDE_HELP_TIMEOUT_ENV_VAR}, then retry."
        ) from exc
    return completed.stdout + completed.stderr


def _claude_help_timeout_seconds() -> float:
    """The deadline `_read_claude_help` gives its help read, read fresh per call.

    Delegates to `hostprobe.read_positive_seconds` and re-raises its
    `HostProbeError` as `SkillsInstallError`, so no foreign exception type
    crosses this module's boundary (the `repo.py` pattern).
    """
    try:
        return read_positive_seconds(
            CLAUDE_HELP_TIMEOUT_ENV_VAR, CLAUDE_HELP_TIMEOUT_DEFAULT_SECONDS
        )
    except HostProbeError as exc:
        raise SkillsInstallError(
            f"ERROR: {exc}\n"
            f"Set {CLAUDE_HELP_TIMEOUT_ENV_VAR} to a positive number of seconds, "
            f"or unset it to use the default of {CLAUDE_HELP_TIMEOUT_DEFAULT_SECONDS:g}."
        ) from exc


def claude_runtime_incantation(root: Path, claude_help_text: str | None = None) -> str:
    """The printable `--plugin-dir` one-shot for Claude Code; never executed.

    It loads this checkout as the plugin for one session: the root is the
    plugin root, and the root manifest's `skills` field names the roster.
    That is a way to try a change before it is released, not an install; the
    install is the released plugin. When the checkout has no root manifest, or
    the installed build does not advertise `--plugin-dir` (decided from
    `claude --help`, injectable as `claude_help_text` so tests stay hermetic),
    the message says so instead of printing a command that would fail.
    """
    manifest = root / PLUGIN_MANIFEST_RELATIVE
    if not manifest.is_file():
        raise SkillsInstallError(
            f"ERROR: {manifest} does not exist\n"
            "The runtime one-shot loads this checkout as the plugin, which needs the "
            "root manifest that names the skills folder.\n"
            "Run this from the repository checkout that carries the plugin, then retry."
        )
    help_text = _read_claude_help() if claude_help_text is None else claude_help_text
    if CLAUDE_PLUGIN_DIR_FLAG not in help_text:
        return (
            f"claude runtime: UNSUPPORTED -- this Claude Code build does not "
            f"advertise {CLAUDE_PLUGIN_DIR_FLAG}\n"
            f"'{CLAUDE_EXECUTABLE} --help' names no {CLAUDE_PLUGIN_DIR_FLAG} flag, so "
            "there is no one-session load to print.\n"
            "Update Claude Code, or install the released plugin instead "
            f"(see {RELEASED_PLUGIN_DOCS})."
        )
    return (
        "# One-session runtime surface for Claude Code; this prints, it never executes.\n"
        f"# Verified against '{CLAUDE_EXECUTABLE} --help': {CLAUDE_PLUGIN_DIR_FLAG} loads a "
        "plugin from a directory for this session only.\n"
        f"# The checkout root is the plugin; {PLUGIN_MANIFEST_RELATIVE} names its skills.\n"
        f"claude {CLAUDE_PLUGIN_DIR_FLAG} {_shell_single_quoted(str(root.resolve()))}\n"
    )


__all__ = [
    "AGENTS",
    "AGENT_CLAUDE",
    "CLAUDE_HELP_TIMEOUT_DEFAULT_SECONDS",
    "CLAUDE_HELP_TIMEOUT_ENV_VAR",
    "CLAUDE_PLUGIN_DIR_FLAG",
    "PLUGIN_MANIFEST_RELATIVE",
    "RELEASED_PLUGIN_DOCS",
    "SCOPES",
    "SKILL_LINK_NAME",
    "SCOPE_GLOBAL",
    "SCOPE_PROJECT",
    "SCOPE_RUNTIME",
    "SkillsInstallError",
    "canonical_skills_root",
    "claude_runtime_incantation",
    "global_skills_dir",
    "install",
    "remove",
    "report",
]
