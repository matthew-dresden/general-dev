---
name: gd-skills-install
description: >-
  Reports how this roster's canonical skills reach Claude Code, which installs
  the released plugin, so nothing is wired and nothing is copied, prints the
  one-session --plugin-dir load when asked, and verifies by resolving every name
  to its SKILL.md through Claude Code's own surface; drives the make
  skills-install target.
---

# gd-skills-install

The canonical skills home is `.agents/skills/<name>/SKILL.md`; every name is
prefixed `gd-`. Claude Code consumes the roster through the released
plugin, whose root manifest names that home, rather than a copy, so there is
exactly one copy of every skill body and no surface can drift from the
canonical set. This skill states that route, prints the one-session load of a
checkout, and verifies by resolving each roster name through Claude Code's own
surface afterward.

This skill never copies or renders a skill body into another location: a
copied skill is a second source of truth, which is the failure this roster
layout exists to prevent. It creates no link either: a symlink in
`~/.claude/skills` loads nothing, because Claude Code reads one folder level
there and the roster is a folder of folders.

This is a native-Mac operation: every scope below runs on this machine and
touches no devcontainer, docker or AWS state. Claude Code is the one agent
this repository ships a skills surface for, and the standing example of the
`flow: claude agent setup pointers` flow of `docs/skills.md`'s Flows section:
it consumes the roster through the released plugin described above, which this
repository does not wire. An agent that can read `.agents/skills` follows the
same two rules this skill verifies: point at the canonical home, never copy it,
and resolve every `gd-` name afterward.

## Invocation map

- Discover the agent surface
  - What this skill runs: `make skills-list SCOPE=global AGENT=claude` (read)
  - Notes: Report the current state: the link an earlier release made, with its
    resolved target, if it is still there, or that Claude Code installs the
    released plugin.
- State the route
  - What this skill runs: `make skills-install AGENT=claude SCOPE=<scope>`
  - Notes: `SCOPE=global` (the default) and `SCOPE=project` write nothing and
    say that Claude Code installs the released plugin; `SCOPE=runtime` prints
    the one-session incantation and changes nothing.
- Verify
  - What this skill runs: None (read)
  - Notes: Resolve every `gd-*` name in the roster (`docs/skills.md`) to a
    `SKILL.md` through Claude Code's own surface; report any name that does not
    resolve.

### Scope semantics

- `global`: Writes nothing. Claude Code gets a note that it installs the
  released plugin, because a symlink in `~/.claude/skills` loads nothing.
- `project`: The repository itself: Claude Code gets the same released-plugin
  note.
- `runtime`: No filesystem change. Prints a one-shot incantation instead; see
  below.

### The runtime incantation

`make skills-install SCOPE=runtime` prints, never executes, the one-shot
incantation: `claude --plugin-dir <checkout>`, which loads this checkout as the
plugin for one session through its root manifest, a way to try a change before
it is released. Printed only when the installed build advertises the flag
(decided from `claude --help` at run time); a build without it gets an explicit
unsupported message pointing at the released plugin in `docs/skills.md`.

## Checks

- the agent's surface resolves to the canonical home
  - Prevents: a second, diverging copy of the roster
  - Failure message: the agent's skill path is a real directory with its own
    SKILL.md files
  - Remedy: Remove the copy and install the released plugin (`docs/skills.md`),
    then re-verify; never merge the two.
- every roster name resolves through the agent
  - Prevents: an agent silently missing skills the rest of the platform assumes
  - Failure message: a roster name does not resolve in the agent's surface
  - Remedy: Re-check the released plugin's install and re-verify; report the
    missing names rather than a partial success.

## Failure semantics

- The agent is not Claude Code: The target refuses a value it does not know and
  names the accepted one. State that this repository ships a skills surface for
  no other agent and stop. Never fall back to copying.
- An entry named `general-dev-skills` at the global scope is not our link: The
  target refuses and names the path: move or delete the entry by hand if it is
  genuinely yours, then re-run.
- An action the skill took did not verify: Re-run the resolution check and
  report the disagreement; never report an install complete from the target's
  exit code alone.
- The operator aborts: No canonical file is ever modified, so an abort leaves
  the roster untouched; the agent surface is left exactly as found.

## Related skills

- `gd-skills-remove` and `gd-skills-scope`: the rest of this family.
- `gd-help`: the index an installed agent uses to discover the roster.
