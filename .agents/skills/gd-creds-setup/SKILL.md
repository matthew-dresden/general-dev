---
name: gd-creds-setup
description: >-
  Manages host credentials through the secrets of a profile and the make
  targets that serve them (add, list, rotate, delete, and deliver into the
  container, never a value on a command line and never a value rendered into the
  conversation, and never a second path to the keychain; ends every store or
  delete with a confirmation naming every credential affected.
---

# gd-creds-setup

Credentials do not live in `shell.env` and are not read from Parameter
Store by the container. Each one is a secret of the profile (the `secrets` of
its `profile.json` in the profiles repository), which names the keychain item
that holds the value; the accounts of `github` and the session of `aws.export`
name the other two host sources, git's own credential helper and
`aws configure export-credentials`. A profile is changed in the profiles
repository, through a pull request, and never by editing a manifest in this
checkout: there is none.
`make push-creds PROFILE=<name>` resolves every value on the host and pushes it
into the container, each secret as one `<NAME>.env` fragment under
`~/.hostcreds/`, which shell startup sources, and removes what the profile no
longer declares. The container never resolves anything itself
(`devcontainer_config.hostcreds` owns the two resolvers and the renderers,
`devcontainer_config.profile_push` the push, and `cli.py`'s `creds-init`,
`profile-push` and `shell-block` subcommands are their CLI half), and this skill
never builds a second path around them. How a push decides what to write is
`docs/profiles.md`'s Pushing a profile section, which this skill does not
restate.

What the make targets cannot decide on their own is the part this skill
supplies: which source a new credential belongs to, whether a name is
even a candidate before anything is stored, and that a store is followed
by an independent verification, a re-read of the keychain item,
never a store trusted on the command's own exit code. That last point is
this skill's one addition to Section 4.2.2's own interaction contract,
"Nothing is assumed to have worked", applied to `make creds-init PROFILE=<name>`:
`stored: <NAME>` on stdout is the command's own claim about what
happened, and every write-shaped item in `## Invocation map` below re-probes
the keychain afterward rather than repeating that claim as this skill's
own.

The one constraint every operation obeys without exception is `## Value
handling`: a value is never placed in a command's arguments, never
printed by this skill into the conversation, and a request to see one is
answered with the exact command the operator runs in their own terminal
instead.

## Invocation map

- Add
  - What this skill runs: Add the secret to the profile (name = the environment
    variable the container should export, `"source": "keychain"`, plus its
    optional `service` and `account` labels) in the profiles clone, check it with
    `make profile-validate PROFILE=<name>`, then `make creds-init PROFILE=<name>`,
    answering the prompt for the new name. Commit and push the profile edit,
    which a pull request in the profiles repository reviews, because a push
    refuses a profile folder with changes that are not pushed. Then
    `make push-creds PROFILE=<name>`.
  - Confirmation: `creds-init`'s own `stored: <NAME>` line, then push-creds'
    push output naming the credential.
  - Verification: `security find-generic-password -s <service>` by hand
    confirms the item exists, and `make verify-container PROFILE=<name>`
    confirms that its fragment is in the container, not empty and of its mode,
    and, when it is the key of the profile's provider, that the login shell
    exports it; a `PASS` does not prove that the fragment holds the current
    value or that a shell exports any other secret (`docs/profiles.md`,
    Verifying), and a store is never trusted from `stored:` alone.
- List
  - What this skill runs: Read the profile itself:
    `jq '.secrets | keys' <profile.json>` (or `python3 -m json.tool` and read
    the keys).
  - Confirmation: None: nothing was written. The profile is the entire list,
    names and labels only; it holds no values.
  - Verification: None: a read has nothing to verify against a copy of itself.
- Rotate
  - What this skill runs: `security delete-generic-password -s <service>` for
    the keychain item (`creds-init` only prompts for items that do not exist
    yet), then `make creds-init PROFILE=<name>` to store the new value, then
    `make push-creds PROFILE=<name>`. For the accounts of `github` the value
    rotates in the host's own credential helper; for `aws.export` the SSO
    session refreshes it.
  - Confirmation: The `deleted:` line `security` prints, then `creds-init`'s
    `stored: <NAME>` line.
  - Verification: The post-store re-probe `make creds-init PROFILE=<name>`
    performs itself (it re-probes and fails the run if the item does not read
    back), plus
    `make verify-container PROFILE=<name>` after the push.
- Delete
  - What this skill runs: Remove the secret from the profile in the profiles
    clone and commit and push the edit, then
    `security delete-generic-password -s <service>` for the keychain item it
    named, then `make push-creds PROFILE=<name>`, which removes its fragment
    from the container.
  - Confirmation: The `deleted:` line `security` prints, then push-creds'
    `removed secret <NAME>` line.
  - Verification: `security find-generic-password -s <service>` exits non-zero
    for the absent item; the profile no longer names it.
- Deliver / re-push
  - What this skill runs: `make push-creds PROFILE=<name>`, then
    `make verify-container PROFILE=<name>`.
  - Confirmation: push-creds' own output, a `wrote <item>` or `removed <item>`
    line for everything it changed.
  - Verification: `make verify-container PROFILE=<name>` re-checks that each
    file is there, not empty and of its mode, the text of a file that holds no
    secret, `gh` signed in as each account, and that git's store answers for
    every account with no VS Code attached;
    `make profile-diff PROFILE=<name>` prints
    `the container matches the profile <name>` when nothing differs.

The keychain `service` label defaults to `devcontainer/general-dev/<NAME>`
(`hostcreds.KEYCHAIN_SERVICE_PREFIX`, then the pinned project name
`repo.PROJECT_NAME`, then the secret's name), so one project's items cannot
collide with another's; the secret's optional `service`/`account` labels
override it, and both `creds-init` and the push resolve through the same builder
(`hostcreds.keychain_find_argv`), so a probe can never address a different item
than the store wrote.

## Git accounts and VS Code

A profile carries more than one git credential when the developer holds more
than one account on the host. `make push-creds PROFILE=<name>` asks this
machine's helper for each account the profile names, by name (the default
account and the account each organization routes to), and writes them all into
the container: one line each in `~/.git-credentials`, and
`credential.helper store` with the username rules in `~/.config/git/config`.
Adding an account is therefore a profile edit plus a host-side step: sign the
account in to this machine's helper, add it to `github.accounts` (and to
`github.orgs` for the organizations it reads) and push the edit, then
`make push-creds PROFILE=<name>`.

A CI runner has no helper to ask. `make ci-git-credentials PROFILE=<name>`
writes the credential file a push of that profile reads, from a token on stdin
(`docs/profiles.md`, under its heading Running it from make). It belongs to a
workflow step and refuses anywhere else, so this skill never runs it on an
operator's machine.

VS Code's Dev Containers extension forwards git requests to this machine
while a window is attached, and rewrites `credential.helper` in
`~/.gitconfig` on every attach. This skill never writes that key in
`~/.gitconfig`, and never tells the operator to: the pushed `store` helper
lives in `~/.config/git/config`, which the extension leaves alone, and that
is what keeps git working once the window closes. The full mechanism is the
Git credentials section of `docs/devcontainer.md`.

## Value handling

1. **A value is never placed in a command's arguments.**
   `make creds-init PROFILE=<name>` prompts via getpass, and
   `make creds-init PROFILE=<name> CREDS_INIT_ARGS='--stdin <NAME>'` reads one
   value from stdin; both paths store it through `security -i`, with the value
   riding the stdin document, never argv. This skill never composes a command
   with the value as a word.
2. **This skill never renders a secret value into the conversation.** A
   request to display a value is answered with the exact
   `security find-generic-password -w -s <service>` command for the
   operator to run in their own terminal, naming the credential and never
   the value, in a refusal, a log line or a summary alike.
3. **The profile never holds a value.** Adding a credential means adding
   a name and labels, nothing else, and this skill never writes a value
   into any file.

## Names

A secret's name must be a valid environment-variable identifier,
because the credential arrives in the container as an environment
variable under that exact name (the profile loader rejects an invalid name with
a problem naming the secret, and `make profile-check PROFILE_FILE=<path>` shows
it). This skill never offers to normalize an invalid name into a valid one: a
silently changed credential name is not the credential the operator asked for,
and the remedy is always to correct the name in the profile and retry.

## Failure semantics

- The profile is missing or invalid: every target that selects a profile stops
  naming the problem, one line for each. Fix the profile, then re-run the
  operation.
- A keychain item is missing: `make creds-init PROFILE=<name>` prompts once per
  missing item, stores it, and re-probes; a store that does not read back fails
  the run naming the credential.
- The profile folder has changes that are not pushed: the push refuses it,
  naming the folder. Commit and push the profile edit, then re-run; the
  skill never sets an override.
- A credential cannot be resolved at push time: `make push-creds PROFILE=<name>`
  fails the whole push naming the credential and its remedy before it writes
  anything: a container is never shipped a subset of the profile (no fallback,
  no skip-and-continue).
- A step needs the operator (SSO, Touch ID): An `aws.export` session needs the
  developer's already-valid AWS SSO session (`aws sso login` refreshes it); the
  keychain may prompt for access. This skill waits for the operator to resolve
  it, then re-runs the identical command that failed, never retrying silently.
- An action the skill took did not verify: Every write-shaped item above
  re-reads the keychain or re-runs `make verify-container PROFILE=<name>` rather
  than trusting a command's exit code. When that verification disagrees, this
  skill reports the action, the verification that failed and the state it left,
  and does not report the operation as complete.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  writes no AWS resource and runs no `terragrunt apply` or `terragrunt destroy`.
- The operator aborts: Nothing is stored until a prompt is answered and
  `creds-init` has completed; an abort leaves the profile, the keychain and the
  container exactly as they were.

## Related specifications

- Section 2, G4: agents reach credentials without any of them touching
  the container's disk as configuration; the fragment files under
  `~/.hostcreds/` are the container's only copy, written by push-creds.
- Section 4.2: `gd-creds-setup`'s own roster entry in `docs/skills.md`, and
  the interaction contract every skill obeys.
- `docs/environment-files.md`'s "Host credentials (hostcreds)" section:
  the operator-facing reference for the secrets of a profile and the targets that
  store, push and verify them.
