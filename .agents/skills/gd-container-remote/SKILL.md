---
name: gd-container-remote
description: >-
  Drives the remote backend's container by opening the engine's forward as a
  background daemon with make connect-start (the SSM, ssh, azure relay or gcp
  IAP forward, picked by kind), manages that daemon's lifecycle (status, stop,
  refresh, list) without touching the instance, points docker and VS Code at the
  instance with make remote, then builds, starts or reopens through the same
  state diagnosis as the local skill, against the cloned checkout in the
  instance's volume; destroys nothing.
---

# gd-container-remote

This skill is the remote-backend counterpart of `gd-container-local`: same
four actions (`make build`, `make start`, `make restart`, `make reopen`),
same never-destroys-anything boundary, one added stage: the container
lives on a remote engine reached through a forward under
mutual TLS: the SSM port forward on an EC2 instance, the azure relay
forward on an azure engine (whose VM-side listener `make connect-start`
starts on demand before opening the forward), the IAP tunnel on a gcp
engine (a supervised `gcloud compute start-iap-tunnel` child), the managed
ssh forward on an
engine declared by an `engine.json` manifest, so the forward and the
context switch come first and every
later step runs against the instance's docker context. The engine's own
kind picks the transport, so this skill carries no per-kind branching of
its own. The container is a
fresh clone from origin in a volume, not a bind mount of this working tree,
which is why the unpushed-work guard (`make check`) matters here and is
carried forward rather than re-implemented.

This skill takes no destructive action and never sets `FORCE`: teardown of
the remote container belongs to `gd-container-lifecycle`, and teardown of
the instance itself to `gd-instance-destroy`.

## Invocation map

Like its local twin, every target below accepts `ENGINE=` in either
argument position, so a run can address one instance's engine explicitly
without switching the machine-wide docker context (the
`flow: ENGINE multi-engine addressing` flow of `docs/skills.md`'s Flows
section).

- Validate the instance
  - What this skill runs: Invoke `gd-instance-list INSTANCE=<name>` first
  - Notes: Its thirteen-check verdict is this skill's precondition; a failure
    there is reported unchanged and stops this skill.
- Open the forward
  - What this skill runs: `make connect-start INSTANCE=<name>`
  - Notes: Opens the forward as a background daemon and returns once docker
    answers through it; idempotent; an already-open forward reports and exits 0.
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
  - Notes: Ensures the forward in the background, then points docker and VS Code
    at the instance's context.
- Build or resume
  - What this skill runs: `make build` / `make start` / `make restart` /
    `make reopen`
  - Notes: The same state diagnosis `gd-container-local` performs, on the
    now-active remote context.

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
    VM-side listener is not running: `make connect-start INSTANCE=<name>` starts
    it, so run that instead. On gcp, an idle IAP drop reestablishes on its own;
    a call that died exactly at a drop boundary is retried by re-running it.
- no unpushed work would be stranded by a rebuild
  - Prevents: a rebuild re-cloning from origin and discarding container-only
    commits
  - Failure message: `make check` reports uncommitted or unpushed work in the
    volume
  - Remedy: State `make check`'s own remedy (push from inside the container),
    wait for the operator, then re-run `make check`; rebuilding is refused until
    it is clean.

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
