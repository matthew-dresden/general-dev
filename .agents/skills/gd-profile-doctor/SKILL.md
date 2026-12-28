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
that acts on a profile, and never prints a value: the targets report names, and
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
    valid is reported before this machine is asked anything. It reads a
    keychain item's password in memory, as a push does, and drops it, so an
    item whose password is empty is not ready, and neither is a read the
    keychain refuses. `make creds-init PROFILE=<name>` is the fix of a missing
    or empty item: it stores over an empty one under the account it stores
    under, and can name one under another account (`docs/environment-files.md`,
    Host credentials). A refused read is fixed by unlocking the keychain or
    allowing the access, then running `make profile-validate PROFILE=<name>`
    again. A keychain that does not answer within the deadline
    (`HOSTCREDS_COMMAND_TIMEOUT_SECONDS`, `docs/profiles.md`) is not ready, and
    its fix is a refused read's, as is the fix of an answer that is not UTF-8
    text. For a profile whose folder no commit has touched, the fix line of a
    missing or empty keychain item says to commit the folder first, since
    `creds-init` refuses a folder no commit touched.
- The container against the profile
  - What this skill runs: `make verify-container PROFILE=<name>`
  - Notes: Names each item the profile declares that the container lacks, never
    a value. It also probes the commands of every bundle in the container
    user's login shell, and fails a selected bundle whose commands are missing
    and a bundle the profile leaves out whose commands are there. It reads
    `~/.git-credentials` and `hosts.yml` for a GitHub token in an entry the
    profile does not declare and names the file and the prefix, never the value.
    For a provider that reads a key it asks the container user's login shell
    whether the key's variable is set and not empty, and for `bedrock` whether
    the exported AWS session has expired by the container's own clock, and never
    prints a value. A `PASS` proves files, modes, text, git's answers and what a
    login shell and the clock say of the provider's credential, not that the
    provider accepts it (`docs/profiles.md`, Verifying).
- What a push would change
  - What this skill runs: `make profile-diff PROFILE=<name>`
  - Notes: Prints one line for each entry a push would add (`+`), change (`~`)
    or remove (`-`), with its section and name, such as
    `+ secrets EXAMPLE_API_TOKEN` or `- secrets RETIRED_TOKEN`. A container
    that records no bundles, which is one built before bundles were recorded
    (any release before 2.0.0), prints `~ bundles (not recorded) (needs a
    rebuild: make rebuild PROFILE=<name>, which records it)`. When the
    container already matches it prints the one line
    `the container matches the profile <name>`. It accepts a profile that is
    not saved, as `profile-validate` does, while `make push-creds
    PROFILE=<name>` refuses one.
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
    credential that expired, name `gd-creds-doctor`. An item the verify groups
    under `only a rebuild applies it` is not this check's: it is the next
    check's, and a push does not clear it.
- the container holds no GitHub token the profile does not declare
  - Prevents: a credential of an account the profile never named sitting in the
    container's git files while every declared item passes
  - Failure message: `make verify-container PROFILE=<name>` prints
    `FAIL no undeclared token in ~/.git-credentials: holds a github token,
    prefix ghs_, in an entry the profile does not declare`, or the same line for
    `~/.config/gh/hosts.yml` or for `another host of ~/.config/gh/hosts.yml`,
    and never the value
  - Remedy: For the first two, name `gd-profile-apply`, which pushes and
    verifies; the push writes the credential file from the profile's accounts
    and signs `gh` out of an account the profile does not declare. For a token
    in another host, which the verify groups under `only a rebuild applies it`,
    name the finding and `gd-container-lifecycle`, since a push does not clear
    it. If the account should be declared, the operator changes the profile
    through a pull request. The skill never reads or prints the token.
- the container holds no account of `gh` that no command can name
  - Prevents: a push that cannot sign an account out, since the account of
    `hosts.yml` is named by something that is not a GitHub user name, such as a
    pasted token
  - Failure message: `make verify-container PROFILE=<name>` prints
    `FAIL gh.accounts (unrecognized): is in the container and the profile does
    not declare it`, after which it prints `For <items>: remove that entry from
    ~/.config/gh/hosts.yml in the container by hand, or rebuild, then check
    again:`, and a push stops before its first step with the same advice
  - Remedy: Name the finding and the two ways out: the operator removes that
    entry from `~/.config/gh/hosts.yml` in the container by hand, or
    `gd-container-lifecycle` rebuilds the container, which recreates it, keeps
    the volumes that outlive a rebuild and pushes the profile again. The skill
    never edits the file, and it never reads or prints the name or the token.
- the provider's credential reaches a login shell
  - Prevents: a container whose files all pass while the key the provider reads
    is not set in the shell a person gets, or the exported AWS session of a
    `bedrock` profile has ended, so the first request of Claude fails
  - Failure message: `make verify-container PROFILE=<name>` prints
    `FAIL login shell exports ZAI_API_KEY: ZAI_API_KEY is not set in the
    container user's login shell, which the zai provider reads as its key`, with
    the profile's own variable and provider, or
    `FAIL aws export example-dev unexpired: the session in
    ~/.hostcreds/aws-export-example-dev.env has expired: run make push-creds
    PROFILE=<name> to replace it`, with the profile's own AWS profile, and never
    a value, a prefix or a length. A check that could not look prints `could not
    be checked` and what it lacked, and is a finding too
  - Remedy: For a key, which the verify groups under `only a rebuild applies
    it`, name the finding and `gd-container-lifecycle`, since the startup block
    that exports the key is written when the container is built. For a session,
    name `gd-profile-apply`, which pushes the session of this machine again; when
    `make profile-validate PROFILE=<name>` says the session of this machine has
    ended, the operator runs the `aws sso login --profile <aws-profile>` it
    names first. The skill never reads or prints a key.
- the container was built with the bundles and the ref the profile selects
  - Prevents: a container that lacks a tool the profile selects, or holds one
    it leaves out, which no push can fix because only a build installs a tool
  - Failure message: `make verify-container PROFILE=<name>` prints
    `FAIL bundles (not recorded): the container was built before bundles were
    recorded, and only a rebuild records them` for a container built before
    bundles were recorded (any release before 2.0.0), or a line such as
    `FAIL no bundle azure: 'az' is in the container and the profile does not
    select the bundle`, after which the verify prints
    `For <items>: only a rebuild applies it, then check again:` and `make
    rebuild PROFILE=<name>`
  - Remedy: Name the finding and `gd-container-lifecycle`, which owns the
    rebuild that records what a container was built with and installs what the
    profile selects. The skill does not read a container that records no
    bundles as having any, and it never edits the profile: if the container is
    right, the operator changes the profile through a pull request.
- the profile is saved
  - Prevents: diagnosing a push that every read says should work, when it is
    refused for the state of the profile folder
  - Failure message: `make push-creds PROFILE=<name>` says the profile folder
    has uncommitted changes or commits that are not pushed, while
    `make profile-validate PROFILE=<name>` and `make profile-diff
    PROFILE=<name>` report nothing wrong
  - Remedy: Name the cause and have the operator commit and push the profile
    in the profiles repository; `gd-profile-apply` then pushes. The skill
    never passes an override.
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
- `gd-container-lifecycle`: owns the rebuild a bundle or ref finding needs.
- `gd-profile-create`: how a profile comes to exist and is first checked.
- `gd-creds-doctor`: the standing read of the credential path, and where a
  credential that expired is repaired.
- `gd-container-verify`: the read of the container's state and unpushed work.
- `gd-env-doctor`: the fuller list of environment findings.
