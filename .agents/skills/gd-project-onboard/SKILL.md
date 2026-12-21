---
name: gd-project-onboard
description: >-
  Takes a fresh clone of this repository to ready-for-setup by creating the two
  gitignored configuration files from their committed examples with make init,
  binds Shift+Enter with make keybindings, and ends by naming the env-setup
  skill for the chosen backend and then gd-profile-create; configures nothing
  else itself.
---

# gd-project-onboard

This skill is the first run on a new checkout: it creates the two private
configuration files every later skill reads, `shell.env` and
`devcontainer-environment-variables.json`, and nothing more. It decides
nothing about what those files contain; `render` and `verify`
(`.claude/plugins/devcontainer/scripts/devcontainer_config/`) own the file
contracts, and `make init` performs the copy from the committed `.example`
files, refusing to overwrite anything already on disk. When a file already
exists, this skill reports that fact and moves on; it never merges, edits or
re-renders an existing file, and re-rendering is `gd-env-setup-local`'s and
`gd-env-setup-remote`'s concern, with the existing files moved aside first. A
container is built from a profile, which no private file holds: the profile is
the next thing to create once those two files are set up (`gd-profile-create`).

## Invocation map

- Create the private files
  - What this skill runs: `make init`
  - Notes: Creates `shell.env` and `devcontainer-environment-variables.json`
    from their examples. Never overwrites an existing file.
- Bind Shift+Enter
  - What this skill runs: `make keybindings`
  - Notes: Host-only; must run on this machine, not in a container. This step is
    the `flow: keybindings setup` flow of `docs/skills.md`'s Flows section.
- Name the next skill
  - What this skill runs: None
  - Notes: Ends by naming `gd-env-setup-local` (this machine is the engine),
    `gd-env-setup-remote` (an EC2 instance is the engine), `gd-env-setup-azure`
    (an azure engine is the engine) or `gd-env-setup-gcp` (a gcp engine is the
    engine), per which backend the operator means to use, and then
    `gd-profile-create`, which creates the profile a container is built from.
    This skill runs none of them.

## Checks

- the two private files exist after `make init`
  - Prevents: every later skill that reads them failing on an absent file
  - Failure message: one of the two paths `make init` creates is missing after
    the run
  - Remedy: Re-run `make init` and report its output verbatim; if it exits
    non-zero, stop and name the error rather than creating any file by hand.
- no private file is tracked by git
  - Prevents: identity or credential material entering version control
  - Failure message: `git ls-files` lists one of the two paths
  - Remedy: Untrack it (`git rm --cached <path>`) exactly as
    `make lint-private`'s own failure output names; never add it to a gitignore
    exception.

## Failure semantics

- `make init` or `make keybindings` exits non-zero: Stop, print the target's own
  output, and name the remedy it states. Never create or patch a file by hand to
  get past the failure.
- An action the skill took did not verify: Re-run the check that failed
  (`## Checks`) and report the result; never report onboarding complete from the
  target's exit code alone.
- The operator aborts: Leaves no partial state beyond the files `make init`
  already wrote; a re-run of this skill is idempotent, since `make init` never
  overwrites.

## Related skills

- `gd-env-setup-local`, `gd-env-setup-remote`, `gd-env-setup-azure` and
  `gd-env-setup-gcp`: the interviews this skill hands off to, one per
  backend; they own what the files contain.
- `gd-profile-create`: the profile a container is built from, which no private
  file holds: its accounts, secrets, AWS profiles and Claude provider.
- `gd-creds-setup`: the credentials of a profile, which no private file holds,
  are what that skill operates on.
