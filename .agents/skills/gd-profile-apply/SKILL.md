---
name: gd-profile-apply
description: >-
  Applies a profile to its container by checking this machine with
  profile-validate, previewing the change with profile-diff, pushing with
  push-creds, and verifying with verify-container, rebuilding only when a
  runtime change needs it; PROFILE on every acting target, and never a secret
  value on a command line or in the conversation.
---

# gd-profile-apply

This skill makes a running container hold what a profile declares: its secrets,
AWS sessions, git and `gh` accounts, AWS config and Claude settings. It runs
the targets below in an order that finds a problem on this machine before
anything is written to the container, shows the operator what will change
before it changes, and ends by re-reading the container rather than trusting
the push's own exit code.

Every acting target takes `PROFILE=<name>`; the skill passes it on each one and
never relies on a default, because a target that acts on the wrong profile
changes the wrong container. The container, its volumes and its engine follow
from the profile; the skill does not take an `ENGINE` or an `INSTANCE` of its
own. How a push resolves each value is `docs/profiles.md`'s Pushing a profile
section; the skill does not restate it. A push refuses a profile folder with
uncommitted changes or commits that are not pushed, while the check and the
preview accept one, so the profile is saved in the profiles repository before
the push step.

## Invocation map

- Check this machine
  - What this skill runs: `make profile-validate PROFILE=<name>`
  - Notes: Read-only. Lists every keychain item, sign-in and AWS session the
    profile names that this machine lacks, each with its fix, and prints
    `approved: <name>` only when none is missing. It runs first, so a push does
    not stop halfway at the first missing item.
- Preview
  - What this skill runs: `make profile-diff PROFILE=<name>`
  - Notes: Read-only, and it accepts a profile that is not saved. Prints one
    line for each entry a push would add (`+`), change (`~`) or remove
    (`-`), with its section and name, such as `+ secrets EXAMPLE_API_TOKEN`,
    and changes nothing. A bundle or the ref that only a rebuild applies says
    so, as in
    `+ bundles terraform (needs a rebuild: make rebuild PROFILE=<name>)`. A
    container that records no bundles, which is one built before bundles were
    recorded (any release before 2.0.0), prints `~ bundles (not recorded)
    (needs a rebuild: make rebuild
    PROFILE=<name>, which records it)`. When the container already matches it
    prints the one line `the container matches the profile <name>`.
- Push
  - What this skill runs: `make push-creds PROFILE=<name>`
  - Notes: Writes what the profile declares into the container from this
    machine. Run only after the operator has seen the preview, and only once
    the profile is saved: it refuses a profile folder with uncommitted
    changes or unpushed commits, which `profile-validate` and `profile-diff`
    do not. It ends with `the profile is in the container` when nothing waits
    for a rebuild, and otherwise with a line that says the files and
    credentials are in and the entries listed above it wait for a rebuild.
- Verify
  - What this skill runs: `make verify-container PROFILE=<name>`
  - Notes: Read-only. Checks each item inside the container and names each
    failure, never a value. It also probes the commands of every bundle in the
    container user's login shell, and a bundle or the ref that only a rebuild
    applies is a failure that says so. After the count of
    failures it names, for each group of items, the command that fixes them,
    with the profile: `make push-creds PROFILE=<name>` for what a push writes and
    for an AWS session that has expired, and `make rebuild PROFILE=<name>` for a
    bundle, the ref, a bundle's commands and a provider's key that the login
    shell does not export, followed by this check again. A `PASS` proves files,
    modes, text, git's answers and what a login shell and the clock say of the
    provider's credential, not that the provider accepts it
    (`docs/profiles.md`, Verifying).
- Rebuild
  - What this skill runs: `make rebuild PROFILE=<name>`
  - Notes: Only when a runtime change needs it, such as a bundle or the ref. It
    destroys container state, so the skill hands it to `gd-container-lifecycle`
    and runs it only through that skill's own confirmation.

## Checks

- this machine holds everything the profile names
  - Prevents: a push that stops at the first missing item and leaves the
    container half written
  - Failure message: `make profile-validate PROFILE=<name>` prints a `MISSING`
    line with its fix for each item, and no `approved:` line
  - Remedy: Name the fix each line gives: `make creds-init PROFILE=<name>` for
    a keychain item, or `gh auth login --hostname github.com` for an account.
    Have the operator run it and re-run the check. The skill stops before the
    push until the check prints `approved: <name>`.
- the profile is saved
  - Prevents: a push refused after the preview looked right, or a container
    that records a ref which does not describe the profile it was given
  - Failure message: `make push-creds PROFILE=<name>` says the profile folder
    has uncommitted changes or commits that are not pushed
  - Remedy: Have the operator commit and push the profile in the profiles
    repository, through a pull request as `docs/environment-setup.md` step 10
    says, then start again at the check. The skill never passes an override.
- the operator has seen what will change
  - Prevents: a push that removes an account or a secret nobody expected to lose
  - Failure message: `make profile-diff PROFILE=<name>` lists a line marked `-`
    (remove) or `~` (change) that the operator did not expect
  - Remedy: Show the preview, ask whether to go on, and stop on anything but a
    yes. The skill never pushes on a silent preview.
- the container holds what the profile declares after the push
  - Prevents: reporting an applied profile while an item did not arrive
  - Failure message: `make verify-container PROFILE=<name>` names each item that
    is not in the container, never its value, and under the count prints
    `For <items>: push the profile again, then check again:` or `For <items>:
    only a rebuild applies it, then check again:` with the commands
  - Remedy: For the push group, re-run `make push-creds PROFILE=<name>` once; if
    the same item fails again, hand the finding to `gd-creds-doctor` and stop.
    For the rebuild group (a `FAIL bundle` line, `FAIL tool ref`, `bundles (not
    recorded)`), do not push again, since a push cannot change it: name
    `gd-container-lifecycle` for the rebuild, as the check below does.
- a change that only a rebuild applies is not reported as applied
  - Prevents: a bundle or a ref that the profile sets and the running container
    does not yet have
  - Failure message: `make profile-diff PROFILE=<name>` still lists a line such
    as `~ tool ref (needs a rebuild: make rebuild PROFILE=<name>)` after the
    push, or the line for a container that records no bundles,
    `~ bundles (not recorded) (needs a rebuild: make rebuild PROFILE=<name>,
    which records it)`
  - Remedy: Name `gd-container-lifecycle` for the rebuild, with what it
    destroys and what survives; this skill does not rebuild by itself. A
    container that records no bundles needs the one rebuild to record them, and
    the skill does not read it as having any bundle.

## Failure semantics

- A target fails: Report its own message and fix verbatim, and stop. A failed
  check never turns into a push, and a failed push is never reported as applied.
- The container is not there: The targets name the profile and the fix; build it
  first with `gd-container-local` or `gd-container-remote`, then start again at
  the check.
- A value is needed: State `make creds-init PROFILE=<name>` and wait. The value
  is entered by the operator at the prompt, never into this conversation and
  never on a command line.
- An action the skill took did not verify: Run
  `make verify-container PROFILE=<name>` and report the item and the failing
  line, never a silent retry.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  writes no AWS resource and runs no Terragrunt command. The rebuild's own
  confirmation belongs to `gd-container-lifecycle`.
- The operator aborts: Nothing is written before the push. After it, say what
  was pushed and run the verify step, so the state left is on record.

## Related skills

- `gd-profile-doctor`: the read-only check to run when an applied profile does
  not behave.
- `gd-profile-create`: how a profile comes to exist.
- `gd-creds-setup` and `gd-creds-rotate`: store or replace a keychain value.
- `gd-container-lifecycle`: owns the rebuild, with its confirmation.
- `gd-help`: the roster index when the right skill is unclear.
