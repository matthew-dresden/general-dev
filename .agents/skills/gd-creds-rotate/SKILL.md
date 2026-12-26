---
name: gd-creds-rotate
description: >-
  Replaces one stored credential of a profile by deleting the old keychain
  item, storing the replacement through the profile's creds-init, pushing the
  profile again, and verifying by re-reading the keychain and verifying the
  container; never accepts, renders or transmits a value on a command line.
---

# gd-creds-rotate

This skill is the rotate operation of the creds family, split out from
`gd-creds-setup` so the standing setup surface stays add-and-deliver while
rotation, the operation with a destructive half, has its own contract.
The value discipline is the one `gd-creds-setup`'s `## Value handling`
states, unchanged: a value is never placed in a command's arguments, never
rendered into the conversation, and a request to see one is answered with
the exact command the operator runs in their own terminal.

The credential of a git account rotates in the host's own credential helper
and an `aws.export` session in the SSO session; only a secret of the profile,
whose source is the keychain, has a delete-and-restore path here, and this skill
states which case applies before touching anything.

## Invocation map

- Remove the old item
  - What this skill runs: `security delete-generic-password -s <service>`
  - Notes: `creds-init` only prompts for items that do not exist yet, so the old
    item must go first. The `deleted:` line is the confirmation.
- Store the replacement
  - What this skill runs: `make creds-init PROFILE=<name>`
  - Notes: Prompts via getpass; `CREDS_INIT_ARGS='--stdin <NAME>'` feeds one
    value from stdin. The value rides stdin, never argv. The profile folder may
    be unsaved, since this target reads and writes nothing of the container.
- Re-push
  - What this skill runs: `make push-creds PROFILE=<name>`
  - Notes: Fails the whole push naming any credential that cannot resolve; a
    container is never shipped a subset of the profile.
- Verify in the container
  - What this skill runs: `make verify-container PROFILE=<name>`
  - Notes: That each file is there, not empty and of its mode, the text of a
    file that holds no secret, `gh` and the git store for each account, and for
    a provider's key that the login shell exports it. A `PASS` does not prove
    that a fragment holds the rotated value or that the provider accepts it
    (`docs/profiles.md`, Verifying).

## Checks

- the old item is gone
  - Prevents: a stale value silently surviving next to its replacement
  - Failure message: `security find-generic-password -s <service>` still
    succeeds after the delete
  - Remedy: Re-run the delete and report its output; never store the replacement
    while the old item reads back.
- the new item reads back
  - Prevents: reporting a store that did not take
  - Failure message: the post-store re-probe `make creds-init PROFILE=<name>`
    performs fails naming the credential
  - Remedy: Re-run `make creds-init PROFILE=<name>`; a store is never trusted
    from `stored:` output alone.
- the container received the rotated value
  - Prevents: the rotation reaching the keychain but not the container
  - Failure message: the push that followed the store prints no
    `wrote secret <NAME>` line for the credential, or
    `make verify-container PROFILE=<name>` reports its fragment missing, empty
    or of the wrong mode
  - Remedy: Fix per that target's own output, re-push, then re-verify; report
    the rotation incomplete until the push has written the credential and the
    check passes. The check does not read the value, so the order of the steps
    (delete, store, push) is what puts the new one there.

## Failure semantics

- The old item cannot be deleted (never existed, access denied): Report
  `security`'s own output; for a never-existed item, proceed straight to the
  store step and say so, rather than pretending a deletion happened.
- A step needs the operator (Touch ID, SSO, the value itself): State exactly
  what is needed and wait; the value is always entered by the operator, never
  requested into the conversation.
- An action the skill took did not verify: Report the step, the verification
  that failed, and the state left (old item deleted, new item not confirmed);
  never report the rotation complete.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  writes no AWS resource and runs no Terragrunt command.
- The operator aborts: Between the delete and the store the credential is
  temporarily absent; the abort is reported as exactly that state, with
  `make creds-init PROFILE=<name>` as the resuming step.

## Related skills

- `gd-creds-setup`: the profile and delivery contract this skill operates
  within; its `## Value handling` applies here verbatim.
- `gd-creds-doctor`: the read-only verification this skill's final check
  reuses.
