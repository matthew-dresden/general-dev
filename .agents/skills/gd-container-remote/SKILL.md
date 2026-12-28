---
name: gd-container-remote
description: >-
  Drives the remote backend's container by opening the engine's forward as a
  background daemon with make connect-start (the SSM, ssh, azure relay or gcp
  IAP forward, picked by kind), managing that daemon without touching the
  instance, pointing docker and VS Code at it with make remote, then builds,
  starts or reopens a profile's container through the same state diagnosis as
  the local skill, against the checkout cloned into the profile's volume;
  destroys nothing.
---

# gd-container-remote

This skill is the remote-backend counterpart of `gd-container-local`: same
four actions (`make build PROFILE=<name>`, `make start PROFILE=<name>`,
`make restart PROFILE=<name>`, `make reopen PROFILE=<name>`), same
never-destroys-anything boundary, one added stage: the container lives on a
remote engine reached through a forward under mutual TLS: the SSM port forward
on an EC2 instance, the azure relay forward on an azure engine (whose VM-side
listener `make connect-start` starts on demand before opening the forward), the
IAP tunnel on a gcp engine (a supervised `gcloud compute start-iap-tunnel`
child), the managed ssh forward on an engine declared by an `engine.json`
manifest, so the forward comes first and every later step runs against the
instance's docker context. The engine's own kind picks the transport, so this
skill carries no per-kind branching of its own.

The profile names the engine: a profile whose `engine` field names the instance
`<name>` is the one a build on that instance is for, and every target below
takes that profile as `PROFILE=<name>`. The container is a fresh clone from
origin in the profile's own volume on the instance, not a copy of this working
tree, so what is not pushed to origin is not in it, and the unpushed-work guard
(`make check PROFILE=<name>`) matters here and is carried forward rather than
re-implemented.

This skill takes no destructive action and never sets an override: teardown of
the remote container belongs to `gd-container-lifecycle`, and teardown of
the instance itself to `gd-instance-destroy`.

## Invocation map

Like its local twin, every target below that acts on a container takes
`PROFILE=<name>`, and the profile's `engine` field names the instance, so a run
addresses one instance's engine without switching the machine-wide docker
context (the `flow: ENGINE multi-engine addressing` flow of `docs/skills.md`'s
Flows section). An `ENGINE=` beside `PROFILE` is accepted only when it names the
engine the profile names, and refused otherwise.

- Validate the instance
  - What this skill runs: Invoke `gd-instance-list INSTANCE=<name>` first
  - Notes: Its thirteen-check verdict is this skill's precondition; a failure
    there is reported unchanged and stops this skill.
- Open the forward
  - What this skill runs: `make connect-start INSTANCE=<name>`
  - Notes: Opens the forward as a background daemon and returns once docker
    answers through it, leaving the active docker context as it was; idempotent;
    an already-open forward reports and exits 0.
    The engine's kind selects the transport: on an azure engine the same target
    starts the VM-side relay listener first, so a cold start there can take tens
    of seconds by design.
- Forward status
  - What this skill runs: `make connect-status INSTANCE=<name>` / `ALL=1`
  - Notes: pid, port, listening per instance; a report is always a success,
    never an error.
- Close the forward
  - What this skill runs: `make connect-stop INSTANCE=<name>` / `ALL=1`
  - Notes: Stops the daemon, verifies the port closed; the instance itself keeps
    running.
- Forward roster
  - What this skill runs: `make connect-list`
  - Notes: Every configured instance's forward state.
- Select the engine
  - What this skill runs: `make remote INSTANCE=<name>`
  - Notes: Optional, since a profile names its own engine and every target below
    aims its docker calls there. Ensures the forward in the background, then
    points docker and VS Code at the instance's context, for the commands that
    take no profile.
- Build or resume
  - What this skill runs: `make build PROFILE=<name>` /
    `make start PROFILE=<name>` / `make restart PROFILE=<name>` /
    `make reopen PROFILE=<name>`
  - Notes: The same state diagnosis `gd-container-local` performs, on the
    remote context the profile names. A build seeds the profile's volume from
    origin and ends by pushing what the profile declares. A profile that sets
    `tool_ref` is built from that ref of origin on every engine, not from this
    checkout, and `DEV=1` lets the ref be a branch, a commit or a tag that is not
    a release instead of a release tag. A profile built with `DEV=1` needs
    `DEV=1` on every later `up` and `reopen`. What such a build, and a reopen of
    the profile, ask of this machine is in `docs/devcontainer.md`, A pinned
    `tool_ref`.

## Checks

- the forward answers before any docker call
  - Prevents: a build failing mid-flight on a dead tunnel instead of at the gate
  - Failure message: `docker version` over the forwarded port does not answer
    within `DOCKER_HANDSHAKE_TIMEOUT`
  - Remedy: Re-run `make connect-refresh INSTANCE=<name>` (an expired SSO, Entra
    or gcloud session or a dropped forward is the usual cause; azure adds
    `az login` before the refresh, gcp adds `gcloud auth login`), then re-probe
    before continuing; a forward that still does not answer is reported, never
    retried silently. On azure, a 404 naming the hybrid connection means the
    VM-side listener is not running: `make connect-refresh INSTANCE=<name>`
    starts it, since it re-runs the recorded command that starts the listener
    first (`make connect-start INSTANCE=<name>` does the same only when no
    forward is open). On gcp, an idle IAP drop reestablishes on its own;
    a call that died exactly at a drop boundary is retried by re-running it.
- this checkout's branch is on origin with no commit missing there
  - Prevents: a remote container cloned from origin that lacks the branch or the
    commits the operator is working on
  - Failure message: `Branch '<branch>' does not exist on origin`, or `<n>
    commit(s) are not on origin/<branch>`
  - Remedy: State the push the refusal names (`git push -u origin <branch>`),
    wait for the operator, then re-run `make build PROFILE=<name>`; never set
    `ALLOW_UNPUSHED=1` on the operator's behalf, because it builds without those
    commits.
- the URL of origin is usable and holds no password
  - Prevents: a password in the URL of origin reaching a volume, a clone or a
    process, and an address that git would read as something else than the
    repository
  - Failure message: `The URL of origin holds a password, so nothing is made`,
    or `The URL of origin is not usable:` with the reason it gives (it starts
    with `-`, it holds white space or a character that is not printable ASCII,
    the port of its authority is not a number, or it has no scheme and a `:`
    before its `@`)
  - Remedy: State the refusal's own text and the `git remote set-url origin` it
    names, wait for the operator, then re-run the command that ran, which the
    refusal names; the rule is in `docs/devcontainer.md`, A pinned `tool_ref`.
- this machine's git credential helper answers for origin
  - Prevents: a clone on the engine that cannot authenticate, and a build that
    waits on a helper that holds a dialog or a prompt
  - Failure message: `This machine's git credential helper did not answer for
    <host> within <N>s`, `This machine's git credential helper did not answer
    for <host>: the call ended with status <N>`, `no git credentials for
    <host>`, `CREDENTIAL_HELPER_TIMEOUT is '<value>', which is not a whole
    number of seconds of 1 or more`, or `Neither timeout nor gtimeout is
    installed`
  - Remedy: State the refusal's own text and the command it names, wait for the
    operator, then re-run the command that ran. For a helper that did not
    answer, the operator stores a credential for the host (`gh auth login`) or
    runs the same command with `CREDENTIAL_HELPER_TIMEOUT=<seconds>` in front,
    which is digits with no unit; for a missing timer, the install it prints;
    the rule is in `docs/devcontainer.md`, Creating the container.
- the profile's tool_ref resolves on origin, for a profile that sets one
  - Prevents: a build from a ref that origin does not have, or from one that
    moves
  - Failure message: `tool_ref '<ref>' is not on origin`,
    `tool_ref '<ref>' is a branch on origin, and a branch moves`,
    `tool_ref '<ref>' is a tag on origin, but not a release tag`,
    `A pinned tool_ref needs an https origin, and this checkout's origin is
    <kind>`, `TOOL_RESOLVE_TIMEOUT is '<value>', which is not a whole number of
    seconds of 1 or more`, `Resolving tool_ref '<ref>' ended with status <N>`,
    `the tool cache folder <path> is owned by another user`, or `Neither timeout
    nor gtimeout is installed`
  - Remedy: State the refusal's own text and the command it names, wait for the
    operator, then re-run the command that ran; never set `DEV=1` on the
    operator's behalf, because it lets a branch or a commit be built, and for a
    missing timer name the install it prints, `brew install coreutils` on macOS.
    An origin that is not an https URL, an http one included, is pointed at the
    https URL of the repository with the `git remote set-url` the refusal
    prints, and a timeout is digits with no unit.
- no unpushed work would be stranded by a rebuild
  - Prevents: a rebuild re-cloning from origin and discarding container-only
    commits
  - Failure message: `make check PROFILE=<name>` reports uncommitted or unpushed
    work in the volume
  - Remedy: State the check's own remedy (push from inside the container, by
    way of `make exec PROFILE=<name>`, or with no terminal `make exec
    PROFILE=<name> CMD='<command>'`, see `docs/devcontainer.md`, A shell or one
    command in the container), wait for the operator, then re-run
    `make check PROFILE=<name>`; rebuilding is refused until it is clean.

## Failure semantics

- `gd-instance-list`'s verdict is not a clean pass: Report its failing check and
  remedy unchanged; no target in `## Invocation map` runs.
- An action the skill took did not verify: Re-read container state after every
  target, exactly as `gd-container-local`'s `## Verification` section states;
  report any disagreement, never retry silently.
- A step needs the operator (SSO login, agent online): State the exact command,
  wait, then re-verify before continuing.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  creates and destroys no AWS resource and runs no Terragrunt command.
- The operator aborts: The forward and the active context are the only state
  this skill changes; both are idempotent and safe to leave.

## Related skills

- `gd-container-local`: the local-backend twin; the state diagnosis and
  verification contract are its statement, carried forward here.
- `gd-container-lifecycle`: the destructive actions this skill never takes.
- `gd-container-verify`: the read-only state checks this skill reuses.
