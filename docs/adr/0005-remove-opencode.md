# 0005: The container installs no opencode, and a profile has no section for it

## Status

Accepted.

## Context

Until release 2.0.0 every container held two coding agents: Claude Code, and
opencode, which a profile configured in its `opencode` section. opencode came
with a configuration file of its own, `.devcontainer/opencode.json`, a folder of
wrapper scripts and libraries for the MCP servers it started, a download of the
GitHub MCP server, shell aliases, notices about the credentials those servers
read, and two provider variables, `ZAI_ENABLED` and `OPENROUTER_ENABLED`, that
the postCreate checked before it provisioned a container. On the Mac, `make skills-install`
could also wire the roster of skills into the skill folder of opencode.

The maintainer decided on 2026-12-21 to remove it, and everything that served
only it, for now. Nothing here is a switch, a stub or a reader of the old form:
the removal is whole, and a later decision can bring an agent back as a change
of its own.

## Decision

- Removed from the container: `.devcontainer/opencode.json`, the folder
  `.devcontainer/opencode/`, `docs/opencode.md`, and the postCreate steps that
  installed the configuration, wrote the aliases, printed the MCP credential
  notices and downloaded the GitHub MCP server. The matching entries of
  `shell.env.example` and the environment docs went with them.
- Removed from the profile: the `opencode` section, in the schema, the loader,
  the rendered toggles, the state a push compares, and every command and
  document that named it. A profile that still has the section is refused,
  listed with the other problems of the file, as `profile: the key 'opencode'
  was removed, because the container no longer installs opencode; delete the
  'opencode' section from the profile`.
- Removed from the Mac: the opencode side of `make skills-install`,
  `skills-remove` and `skills-list`. `AGENT` takes `claude` only, so
  `AGENT=opencode` and `AGENT=both` are refused. An earlier release made a link
  at `~/.config/opencode/skills/general-dev-skills`, and no target removes it
  now, so delete that link by hand.
- Kept, because Claude Code uses it: `.devcontainer/claude-providers/`, whose
  `zai` and `openrouter` providers read `ZAI_API_KEY` and `OPENROUTER_API_KEY`
  through `apiKeyHelper`, the host credentials and `~/.hostcreds` that deliver
  those keys, the `claude` section of a profile, the `claude-code` feature, the
  managed settings, `CLAUDE_CONFIG_DIR`, the GitHub CLI and git credential
  work, and `AGENTS.md`, which is a link to `CLAUDE.md`. `gcloud` and the
  Session Manager plugin stay as the tools of the `gcp` and `aws` bundles, which
  serve cloud work and not any one agent.
- One rule outlives the section. A config root from before this release holds
  `opencode.json`, and its postCreate refuses to provision unless both provider
  variables are set. A build of such a root sets `ZAI_ENABLED` and
  `OPENROUTER_ENABLED` to `0` in the container, only when `opencode.json` is in
  the config folder, and a root without it gets neither variable. A pinned
  `tool_ref` of an earlier release is such a root.

## Consequences

- This is a breaking change, released as 2.0.0. A profile with the section no
  longer loads, so delete the `opencode` section from each profile in a
  profiles repository, and move its pin of gd-kit to this release together with
  that edit: an earlier gd-kit requires the section and refuses a profile
  without it. [The profile reference](../profiles.md) says the same where the
  schema is.
- A container that exists keeps what it was built with until it is rebuilt.
  `profile-diff` and `verify-container` no longer mention a provider variable,
  so a container built before this release shows no difference for them.
- The check that both provider variables were set was also the one thing that
  stopped a container built straight from `devcontainer.json`, with no profile,
  from provisioning. With the check gone such a container provisions. A build
  through `make` always has a profile, so it is not affected.
- The skills targets and the three `gd-skills-*` skills stay, with one value of
  `AGENT`, because Claude Code has its own link of the same roster. Whether they
  are still worth keeping is a decision for later.
