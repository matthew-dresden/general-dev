# 0006: The skills targets and the three skills that drove them are removed

## Status

Accepted.

## Context

Until release 2.0.0 three make targets, `skills-install`, `skills-remove` and
`skills-list`, reported how the roster of skills in `.agents/skills` reaches
Claude Code on the Mac, and three skills, `gd-skills-install`,
`gd-skills-remove` and `gd-skills-scope`, drove them. They took two selectors,
`AGENT` and `SCOPE`.

Claude Code installs the roster from the released plugin ([Releasing the
plugin](../skills.md#releasing-the-plugin)), so the targets had nothing left to
wire. `skills-install` wrote no link, and `skills-remove` and `skills-list`
dealt only with the link that an earlier release made. [ADR
0005](0005-remove-opencode.md) left the question of keeping them for later.

The maintainer decided on 2026-12-21 to remove them, and everything that existed
only for them, in the same release that removes the second agent.

## Decision

- Removed: the targets `skills-install`, `skills-remove` and `skills-list`, their
  entries in `make help`, the `AGENT` and `SCOPE` selectors, the three
  subcommands of `devcontainer_config.cli` that the targets ran, and the module
  behind them.
- Removed: the skills `gd-skills-install`, `gd-skills-remove` and
  `gd-skills-scope`, the `skills-` family of `gd-help`, and the flow that only
  `gd-skills-install` covered.
- Kept, because Claude Code uses it: `.agents/skills/` as the one home of the
  roster, the released plugin and its manifest, and every other skill.
  `claude --plugin-dir <checkout>` is a Claude Code option, so a person who wants
  to try a change before it is released still has it.

## Consequences

- This is a breaking change, released as 2.0.0 with the other removals. A command
  line that runs one of the three targets fails, because no rule defines it, and
  a script that sets `AGENT` or `SCOPE` for them has nothing to set.
- Release 0.1.0 made a link in the skill folder of Claude Code when its
  `skills-install` ran, and `skills-remove` was the only thing that removed it.
  No target does now, so a person deletes that link by hand.
  [The upgrade note](../environment-setup.md#upgrading-from-a-release-before-200)
  names it.
- Nothing else is lost. The roster in `.agents/skills` is unchanged, and Claude
  Code reads it from the plugin as before.
