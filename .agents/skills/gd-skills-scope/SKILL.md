---
name: gd-skills-scope
description: >-
  Decides and states which scope Claude Code's surface receives (the released
  plugin at the global and project scopes, or the printed one-shot runtime
  incantation), never by moving or deleting canonical files, and verifies the
  scoped set resolves; drives the make skills-list target.
---

# gd-skills-scope

The roster is organized in families (see `gd-help`): a laptop-repair agent
needs the env- and creds- families but not instance-; a fleet-operations
agent needs instance- and container- but not skills-. Scoping is a property
of the consumer, so it is recorded where the consumer reads it: the
agent's skill directory, the checkout the agent runs in, or a one-shot
runtime override, never by deleting from `.agents/skills`.

This family's scoping surface is the choice of AGENT and SCOPE on the
native Mac (no devcontainer, docker or AWS involvement), and Claude Code is
the one agent:

- `SCOPE=global` and `SCOPE=project` scope Claude Code to the whole roster
  through the released plugin, not through a link: the output says so, and
  `SCOPE=global` also reports the link an earlier release made if it is still
  there.
- `SCOPE=runtime` scopes a single launch with a printed (never executed)
  one-shot incantation, `claude --plugin-dir <checkout>` (printed only when the
  installed build advertises the flag; otherwise an explicit unsupported
  message pointing at the released plugin).

## Invocation map

- Collect the scope
  - What this skill runs: None
  - Notes: Ask which scope (`SCOPE=global|project|runtime`) the surface should
    receive, for the one agent (`AGENT=claude`); an unclear answer is re-asked,
    never defaulted.
- Apply
  - What this skill runs: `make skills-install AGENT=claude SCOPE=<scope>`
  - Notes: States the route for the chosen scope; `SCOPE=runtime` prints the
    incantation for the operator to run, and nothing else happens.
- Verify
  - What this skill runs: `make skills-list AGENT=claude SCOPE=<scope>`
  - Notes: Every scoped-in route reports the released plugin or the earlier
    link; anything else names the drift. The canonical home still holds every
    roster name.

## Checks

- the scoped set matches the stated scope exactly
  - Prevents: an agent silently gaining skills it was never meant to see
  - Failure message: the surface resolves a route outside the stated scope
  - Remedy: Re-apply the scoping with `make skills-install` for the stated
    AGENT/SCOPE and re-verify with `make skills-list`; report the extra routes
    rather than proceeding.
- the canonical home is untouched
  - Prevents: scoping one agent by deleting from the shared roster
  - Failure message: `.agents/skills` no longer holds every roster name
  - Remedy: `git restore .agents/skills` and stop; scoping never removes
    canonical files.

## Failure semantics

- The scope statement is ambiguous: Re-ask with the AGENT/SCOPE values spelled
  out; never interpret "everything" into a scope the operator did not name.
- An existing entry is not ours: The list target refuses and names the path;
  move or delete it by hand only if it is genuinely yours.
- An action the skill took did not verify: Re-run `make skills-list` over the
  full roster and report each disagreement; never a silent retry.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  writes no configuration at all, and prints only.
- The operator aborts: The canonical home is untouched by construction, and
  nothing else was written.

## Related skills

- `gd-skills-install` and `gd-skills-remove`: stating the route and unwiring
  the earlier link, which scoping composes.
- `gd-help`: the family map this skill's scope statements use.
