---
name: gd-profile-create
description: >-
  Creates a new profile as a copy of an existing one with make profile-init
  PROFILE=<new> FROM=<existing>, interviews for what differs, edits the copy by
  names only, checks it with make profile-validate PROFILE=<name> and make
  profile-check, and ends at the pull request in the profiles repository titled
  feat(<name>): add the profile; never accepts a secret value and never commits
  or pushes for the operator.
---

# gd-profile-create

This skill takes a developer from "I need a profile for a new context" to a
profile file that is valid, that this machine can serve, and that waits for a
pull request in the profiles repository. A profile holds names only: the names
of keychain items, of AWS profiles and of git and `gh` accounts. The skill never
asks for, accepts or prints a value, and the one place a value is ever entered
is `make creds-init PROFILE=<name>`, which the operator runs.

The skill starts from a copy because a profile is long and most of it repeats
from one context to the next. `make profile-init PROFILE=<new> FROM=<existing>`
writes the copy and nothing else; the skill then changes only what differs, and
every other field stays as the source had it. A profiles repository that holds
no profile has nothing to copy, and its first profile is written by hand
(`docs/profiles.md`, The first profile); the skill then starts at the check of
the file. The schema and its cross-field rules are `docs/profiles.md`'s Schema
reference and Cross-field rules sections; the skill does not restate them,
because `make profile-validate PROFILE=<name>` and `make profile-check` enforce
them.

Two optional keys choose what a container is built with: `bundles`, the sets of
tools on top of the core, and `tool_ref`, the release of the tooling. A build
applies them and a push cannot, so once the profile is merged and its container
exists, `make profile-diff PROFILE=<name>` lists a change to either as needing
`make rebuild PROFILE=<name>`, and a container built before bundles were
recorded, which is one of any release before 2.0.0, shows
`~ bundles (not recorded)` until it is rebuilt once. The skill leaves both keys
as the source had them unless the operator asks for a change.

## Invocation map

- Find the source
  - What this skill runs: `make profile-list`
  - Notes: Read-only. Lists every profile in the profiles repository, so the
    operator picks the one to copy and sees a name that is already taken. A
    folder whose name the schema refuses is listed as `name refused` with the
    reason, and is not a source to copy.
- Copy
  - What this skill runs: `make profile-init PROFILE=<new> FROM=<existing>`
  - Notes: Writes `$GD_PROFILES_DIR/profiles/<new>/profile.json` and nothing
    else. It fails, writing nothing, for a name outside the grammar, a name that
    is taken, a source that does not exist or is not valid, and a
    `GD_PROFILES_DIR` that is not set or not a git repository.
- Check the file
  - What this skill runs: `make profile-check PROFILE_FILE=<path>`
  - Notes: Validates the file against the schema and prints every problem, so
    an edit that breaks a rule is found before this machine is asked anything.
- Check this machine
  - What this skill runs: `make profile-validate PROFILE=<new>`
  - Notes: Reads the file as it stands, committed or not. Lists each keychain
    item, account sign-in or AWS session the profile names that this machine
    lacks, with its fix, and prints `approved: <new>` only when none is missing.
- Store a missing secret
  - What this skill runs: `make creds-init PROFILE=<new>`
  - Notes: Run by the operator, who enters each value at the prompt. The skill
    names the target and waits; see `gd-creds-setup`. It selects the profile as
    a container target does, so a folder that no commit has touched stops it
    with `has no commit yet`: the operator commits the copy on a branch of the
    profiles clone first, since the skill stages and commits nothing.

## Checks

- the new name is free and follows the grammar
  - Prevents: overwriting a profile that exists, or a name that cannot be a
    folder, a container name or a git ref
  - Failure message: `make profile-init PROFILE=<new> FROM=<existing>` names
    `PROFILE` and what is wrong with it: not set, not a name, reserved, or taken
  - Remedy: Run `make profile-list`, choose a name that is not there, and
    re-run. The skill never deletes or replaces an existing profile folder.
- the copy came from the profile the operator named
  - Prevents: a new profile that carries the accounts and secrets of the wrong
    context
  - Failure message: `make profile-init PROFILE=<new> FROM=<existing>` names
    `FROM` and lists the profiles that exist, or lists every problem of a source
    that is not valid
  - Remedy: Choose a source from the list, or repair the source with its own
    pull request first; the skill never edits a profile other than the new one.
- the edited file holds names only
  - Prevents: a token, a password or an email address in a file that is
    committed
  - Failure message: `make profile-check` reports a field that is not a valid
    name, naming the file and the place in it
  - Remedy: Replace the value with the name of the keychain item that holds it,
    and have the operator store the value with `make creds-init PROFILE=<new>`.
- this machine has what the profile names
  - Prevents: a profile merged and then failing on its first push
  - Failure message: `make profile-validate PROFILE=<new>` prints a `MISSING`
    line with its fix for each item, and no `approved:` line
  - Remedy: Name the fix the line gives, have the operator run it, and re-run
    `make profile-validate PROFILE=<new>` until it prints `approved: <new>`.

## Failure semantics

- A target fails: Report its own message and fix verbatim. Never retry with a
  different name or a forced overwrite, and never create the folder by hand.
- The operator wants a value stored: State `make creds-init PROFILE=<new>` and
  wait. The value is entered by the operator at the prompt, never into this
  conversation and never on a command line.
- An action the skill took did not verify: Re-run `make profile-check` and
  `make profile-validate PROFILE=<new>`; report the step and the failing line,
  never a silent retry.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  writes one file in the profiles clone and touches no AWS resource.
- The operator aborts: The copy stays in the profiles clone as an untracked
  file; say where it is and that the operator may delete it, since the skill
  does not.

## Ending at the pull request

A profile reaches the people who use it through the profiles repository, so the
skill ends by stating the next step and stopping there. The operator reviews the
diff in the profiles clone, commits it on a branch and opens a pull request
titled `feat(<new>): add the profile`; the title is the one
`make profile-init PROFILE=<new> FROM=<existing>` prints. The skill stages,
commits and pushes nothing, because the profiles repository has its own review.
Once the profile is merged, `gd-profile-apply` puts it into a container.

## Related skills

- `gd-profile-apply`: the next skill, once the profile is merged.
- `gd-profile-doctor`: the read-only check of a profile against this machine and
  its container.
- `gd-creds-setup`: stores the keychain items a profile's secrets name.
- `gd-help`: the roster index when the right skill is unclear.
