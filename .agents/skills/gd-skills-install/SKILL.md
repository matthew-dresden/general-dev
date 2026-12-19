---
name: gd-skills-install
description: >-
  Installs this roster's canonical skills into an agent's skill surface by
  verifying the agent reads .agents/skills directly or wiring a symlink to it,
  never copying files, and says that Claude Code installs the released plugin
  instead; verifies the install by resolving every name to its SKILL.md through
  the agent's own surface; drives the make skills-install target.
---

# gd-skills-install

The canonical skills home is `.agents/skills/<name>/SKILL.md`; every name is
prefixed `gd-`. Claude Code consumes the roster through the released
plugin, whose root manifest names that home, rather than a copy, so there is
exactly one copy of every skill body and no surface can drift from the
canonical set. This skill reproduces that single-source wiring for any agent
that can be wired: point the agent's skill directory at the canonical home,
by symlink where the agent supports one, and verify by resolving each roster
name through the agent's own surface afterward.

This skill never copies or renders a skill body into another location: a
copied skill is a second source of truth, which is the failure this roster
layout exists to prevent.

This is a native-Mac operation: every scope below runs on this machine and
touches no devcontainer, docker or AWS state. The two agents this
repository ships wiring for are the standing example of the
`flow: opencode/claude agent setup pointers` flow of `docs/skills.md`'s
Flows section: opencode reads `.agents/skills` directly (the canonical
home needs no pointer), and Claude Code consumes the roster through the
released plugin described above, which this repository does not wire.
Wiring any other agent follows the same two rules this skill verifies, point
at the canonical home and never copy it, and resolves every `gd-` name
afterward.

## Invocation map

- Discover the agent surface
  - What this skill runs: `make skills-list SCOPE=global AGENT=<agent>` (read)
  - Notes: Report the current state per agent: installed (with the resolved
    target), native (project), not installed, or, for Claude Code, that it
    installs the released plugin.
- Wire
  - What this skill runs: `make skills-install AGENT=<agent> SCOPE=<scope>`
  - Notes: `SCOPE=global` (the default) creates one `general-dev-skills` symlink
    in opencode's user-level skill directory, pointing absolutely at this
    checkout's `.agents/skills`; `SCOPE=project` reports that opencode reads the
    checkout natively; `SCOPE=runtime` prints the agent's one-shot incantation
    and changes nothing. Claude Code is not wired at `global` or `project`: the
    output says it installs the released plugin.
- Verify
  - What this skill runs: None (read)
  - Notes: Resolve every `gd-*` name in the roster (`docs/skills.md`) to a
    `SKILL.md` through the agent's own surface; report any name that does not
    resolve.

### Scope semantics

- `global`: Symlink named `general-dev-skills` in `~/.config/opencode/skills`
  (opencode), absolute target, recorded in the output. Refuses any existing
  entry of that name that is not already our symlink. Claude Code gets a note
  that it installs the released plugin, because a symlink in `~/.claude/skills`
  loads nothing.
- `project`: The repository itself: opencode is native (`.agents/skills`,
  nothing to wire); Claude Code gets the same released-plugin note.
- `runtime`: No filesystem change. Prints a one-shot incantation instead; see
  below.

### The runtime incantation

`make skills-install SCOPE=runtime` prints, never executes, the one-shot
incantation for the selected agent:

- opencode: an `OPENCODE_CONFIG` incantation whose JSON carries a
  `skills.paths` override. Because an `OPENCODE_CONFIG` file REPLACES the
  project config rather than merging with it, the printed JSON embeds the
  provider/model block read from `.devcontainer/opencode.json` at
  generation time; a bare skills-only override would launch opencode
  with no provider at all.
- Claude Code: `claude --plugin-dir <checkout>`, which loads this checkout
  as the plugin for one session through its root manifest, a way to try a
  change before it is released. Printed only when the installed build
  advertises the flag (decided from `claude --help` at run time); a build
  without it gets an explicit unsupported message pointing at the released
  plugin in `docs/skills.md`.

## Checks

- the agent's surface resolves to the canonical home
  - Prevents: a second, diverging copy of the roster
  - Failure message: the agent's skill path is a real directory with its own
    SKILL.md files
  - Remedy: Replace the copy with a symlink to the canonical home (the agent's
    own skill directory entry `general-dev-skills`), then re-verify; never merge
    the two.
- every roster name resolves through the agent
  - Prevents: an agent silently missing skills the rest of the platform assumes
  - Failure message: a roster name does not resolve in the agent's surface
  - Remedy: Re-run the wiring step and re-verify; report the missing names
    rather than a partial success.

## Failure semantics

- The agent cannot follow a symlink: State that fact and stop; ask the operator
  to choose between the agent's own indirection mechanism and not installing.
  Never fall back to copying.
- An existing global entry named `general-dev-skills` is not our symlink: The
  target refuses and names the path: move or delete the entry by hand if it is
  genuinely yours, then re-run. Never replace an entry the target did not
  create.
- An action the skill took did not verify: Re-run the resolution check and
  report the disagreement; never report an install complete from the wiring
  step's exit code alone.
- The operator aborts: No canonical file is ever modified, so an abort leaves
  the roster untouched; the agent surface is left exactly as found.

## Related skills

- `gd-skills-remove` and `gd-skills-scope`: the rest of this family.
- `gd-help`: the index an installed agent uses to discover the roster.
