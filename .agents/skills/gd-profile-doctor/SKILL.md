---
name: gd-profile-doctor
description: >-
  Read-only diagnosis of one profile, running profile-validate for this
  machine, verify-container and profile-diff for the container, and status for
  its state, then reporting each finding with the exact target or skill that
  fixes it; performs no repair of its own and never prints a secret value.
---

# gd-profile-doctor

This skill answers "why does this profile not work here" without changing
anything. A profile can fail in three places: the file itself, this machine
(a keychain item, a sign-in or an AWS session it names is missing) and the
container (it does not hold what the profile declares). The skill reads all
three, in that order, and reports each finding with the one command or skill
that fixes it. It runs only read targets, passes `PROFILE=<name>` to each one
that acts on a profile, and never reads a value: the targets report names, and
the skill repeats names only.

The checks themselves belong to the targets. The profile-validate target owns
the list of what a machine must have, and the verify-container target owns what
a container must hold; the skill runs them and does not keep a second list that
could drift. How each reads is `docs/profiles.md`'s Checking this machine and
Pushing a profile sections.

## Invocation map

- The file and this machine
  - What this skill runs: `make profile-validate PROFILE=<name>`
  - Notes: Validates the file as it stands, then lists every missing keychain
    item, account sign-in or AWS session with its fix. A profile that is not
    valid is reported before this machine is asked anything.
- The container against the profile
  - What this skill runs: `make verify-container PROFILE=<name>`
  - Notes: Names each item the profile declares that the container lacks, never
    a value.
- What a push would change
  - What this skill runs: `make profile-diff PROFILE=<name>`
  - Notes: Prints what a push would add, change or remove, by section and name.
    An empty result means the container already matches.
- The container's state
  - What this skill runs: `make status`
  - Notes: Needs no `PROFILE`. Lists the backend and every container this
    project owns with its profile, image and volumes, so a finding about a
    missing container is told apart from a finding about a missing item.

## Checks

- the profile file is valid
  - Prevents: diagnosing the machine against a profile that cannot be read
  - Failure message: `make profile-validate PROFILE=<name>` lists every problem
    as the file and the place in it
  - Remedy: Name the field and have the operator edit the profile and open a pull
    request in the profiles repository; the skill never edits a profile.
- this machine has every item the profile names
  - Prevents: a push that fails on the first item it cannot find
  - Failure message: `make profile-validate PROFILE=<name>` prints a `MISSING`
    line for each item, and no `approved:` line
  - Remedy: Name the fix on the line: `make creds-init PROFILE=<name>` for a
    keychain item, `gh auth login --hostname github.com` for an account, or
    `aws sso login --profile <aws-profile>` for a session. The operator runs it.
- the container holds what the profile declares
  - Prevents: a container that looks healthy while an account or a secret never
    arrived
  - Failure message: `make verify-container PROFILE=<name>` names each item that
    is missing
  - Remedy: Name `gd-profile-apply`, which pushes and verifies; for a single
    credential that expired, name `gd-creds-doctor`.
- the finding is not about a container that is absent
  - Prevents: reporting every item as missing when there is no container to
    hold any
  - Failure message: `make status` reports no container for the profile
  - Remedy: Name `gd-container-local` or `gd-container-remote`, which build it,
    and report no item-level findings until it exists.

## Failure semantics

- A target fails: Report its own message and fix verbatim. A failing read is a
  finding, never a reason to run a repair.
- A command the target needs is not installed: The target names it and stops;
  report that, because a list of findings that left it out would be incomplete.
- An action the skill took did not verify: Not applicable by construction: the
  skill runs nothing that changes state, so there is nothing to verify beyond
  the reads themselves.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  writes nothing and calls nothing against AWS.
- The operator aborts: Nothing to unwind: the machine and the container are
  exactly as they were.

## Related skills

- `gd-profile-apply`: runs the repair this skill names for a container finding.
- `gd-profile-create`: how a profile comes to exist and is first checked.
- `gd-creds-doctor`: the standing read of the credential path, and where a
  credential that expired is repaired.
- `gd-container-verify`: the read of the container's state and unpushed work.
- `gd-env-doctor`: the fuller list of environment findings.
