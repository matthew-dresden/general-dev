---
name: gd-creds-doctor
description: >-
  Verifies the credential path end to end, checking that the profile loads and
  every keychain item its secrets name exists, every item it declares reached
  the container, and every stored value rotates on request, reporting each
  finding with the exact make target that fixes it and performing no repair of
  its own.
---

# gd-creds-doctor

This skill is the creds family's standing read: the same four secrets checks
`gd-env-doctor`'s `## Findings` defines, run on demand rather than as part of
a full environment report, plus the one thing a doctor-shaped skill does not
do, driving the repair to green by naming the exact remediation target for
each finding. It reports and repairs only through the make targets below; it
never reads a credential value (presence probes only, `>/dev/null`), never
edits the profile, and never pushes a partial profile.

The check definitions are deliberately not restated here: `gd-env-doctor`'s
secrets group owns their exact sources and remedies, and two copies would
drift. This skill invokes that group's checks as its own first section and
adds the repair loop. It is also the standing place for the
`flow: credential expiry troubleshooting` flow of `docs/skills.md`'s Flows
section: a credential the container reports as expired, whether the rendered
fragment's own `notice: <NAME> expired` line, which quotes the push of the
profile (`make push-creds PROFILE=<name>`), or an SSO session a probe reports
expired, is diagnosed by the read step and cleared by the repair step
(`make creds-init PROFILE=<name>` to restage a keychain value, `aws sso login`
to refresh the session, then `make push-creds PROFILE=<name>`), each verified by
the closing re-read.

## Invocation map

- Read
  - What this skill runs: The four secrets checks of `gd-env-doctor`'s
    `## Findings`, run for this checkout
  - Notes: Profile load, keychain presence per secret, container delivery via
    `make verify-container PROFILE=<name>`, name validity.
- Repair
  - What this skill runs: `make creds-init PROFILE=<name>` for missing items;
    `gd-creds-rotate` for stale values; `make push-creds PROFILE=<name>` and
    `make verify-container PROFILE=<name>` after any repair
  - Notes: One repair per finding, re-reading after each; the profile is the
    source of truth for what must resolve.

## Checks

- git works for every account with no VS Code window attached
  - Prevents: git that works only while a window is attached, which fails the
    moment an agent or a `docker exec` runs without one, or a work-organization
    repository that fails while personal ones work
  - Failure message: `make verify-container PROFILE=<name>` reports
    `FAIL git credentials of <account>: is not answered by the container's git store`
  - Remedy: `make push-creds PROFILE=<name>`. If an account fails to resolve, the
    message names it: sign that account in to this machine's credential helper,
    then push again. Never set
    `credential.helper` in the container's `~/.gitconfig`: VS Code rewrites it
    on every attach (the Git credentials section of `docs/devcontainer.md`).
- every finding from the read step is either green or repaired
  - Prevents: reporting a credential path healthy while a finding stands
  - Failure message: the closing re-read still reports a finding
  - Remedy: Name the finding, the target that fixes it, and stop; never report a
    clean bill from the pre-repair read.
- no repair widened the profile
  - Prevents: a "fix" that adds secrets the operator never asked for
  - Failure message: the profile changed during the run
  - Remedy: Restore the profile (it is the operator's file; `git diff` in the
    profiles repository shows the edit, so report it and let the operator
    decide) and re-run the read.

## Failure semantics

- The profile is missing or invalid: a missing one is named by the selection
  that fails; an invalid one fails with one line for each problem, naming the
  file and the place in it. Fix the profile, then re-run the read; never patch
  around it.
- A step needs the operator (SSO, Touch ID, the value itself): State the exact
  need and wait; values are entered by the operator, never into this
  conversation.
- An action the skill took did not verify: Re-run
  `make verify-container PROFILE=<name>` and the presence probes; report the
  step and the failing verification, never a silent retry.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  writes no AWS resource and runs no Terragrunt command.
- The operator aborts: Repairs already applied stay applied and are reported as
  such; the closing re-read is the record of what state was left.

## Related skills

- `gd-env-doctor`: owns the four check definitions this skill runs by
  reference.
- `gd-creds-setup` and `gd-creds-rotate`: the add and rotate operations the
  repair loop names.
