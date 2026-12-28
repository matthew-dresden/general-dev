---
name: gd-engine-ssh
description: >-
  Owns the SSH engine kind's lifecycle end to end, scaffolding the engine.json
  manifest with make engine-init, proving reachability with the one-shot make
  engine-verify, building a profile's container on it, and tearing the engine
  whole down with make engine-remove behind its CONFIRM=remove gate; also drives
  the forward lifecycle (connect-start, connect-status, connect-stop,
  connect-refresh, connect-list) for ssh engines.
---

# gd-engine-ssh

This skill exists for the engine kind that is not an EC2 instance: a
generic SSH endpoint with Docker, declared wholly by
`remote-instances/<name>/engine.json` (see `devcontainer_config.instances`).
An ssh engine has no AWS session, no Terragrunt deployment, no Parameter
Store prefix and no certificates behind it (the manifest is the whole
declaration), so every EC2-shaped question ("is the instance running",
"where is its state bucket") is replaced by exactly one question: can this
machine reach the engine's docker through an ssh forward? That question is
what `make engine-verify` answers, one shot at a time.

A container reaches an ssh engine through a profile whose `engine` field names
the instance: `PROFILE=<name>` on a target is what aims it there, and the skill
passes it on every target that acts on a container.

The asymmetry this skill never blurs: EC2 instances are provisioned,
powered and destroyed through the instance- targets (`gd-instance-create`,
`gd-instance-fleet`, `gd-instance-destroy`); an ssh engine is scaffolded,
verified and removed through this skill's three targets. The teardown
refuses to run while a project container still exists on the engine, the
same way `GATE-DESTROY` refuses on unpushed work: destroy the containers
first, deliberately.

## Invocation map

- Scaffold an ssh engine
  - What this skill runs:
    `make engine-init INSTANCE=<name> HOST=<host> USER=<user>` (PORT= and
    DOCKER_ADDR= optional; a Windows engine needs Docker Desktop exposed on
    tcp://localhost:2375, passed as DOCKER_ADDR=tcp://localhost:2375)
  - Confirmation: None: writes the manifest and nothing else.
  - Verification: `make list-instances` shows the engine with its reachability;
    the manifest reads back through `instances.engine_manifest`.
- Prove the engine is reachable
  - What this skill runs: `make engine-verify INSTANCE=<name>`
  - Confirmation: None: opens the forward, handshakes docker, closes the
    forward; no daemon is left running and no context switch happens.
  - Verification: The `Verified:` line names server and api versions; on failure
    the ssh diagnosis names the endpoint, the port and, for a socket-path
    destination on a Windows engine, the platform rule.
- Open the forward for real work
  - What this skill runs: `make connect-start INSTANCE=<name>`, which leaves the
    active docker context alone (or `make remote INSTANCE=<name>`, which also
    makes the engine's context the active one); the engine's own
    kind selects the ssh transport, so no transport variable is needed. An
    explicit `DEVCONTAINER_TRANSPORT` that contradicts the kind is refused
    naming the conflict
  - Confirmation: None: the daemon holds the tunnel, not a terminal.
  - Verification: `make connect-status INSTANCE=<name>` reports pid, port and
    listening; `make build PROFILE=<name>` answers through the context.
- Manage the forward daemon
  - What this skill runs: `make connect-status` / `make connect-stop` /
    `make connect-refresh` / `make connect-list` (INSTANCE= or ALL=1 for the
    first three)
  - Confirmation: None: refresh re-runs the recorded command and can never aim
    at a different engine.
  - Verification: Each target verifies its own effect: stop verifies the port
    actually closed before reporting.
- Build and inspect
  - What this skill runs: `make build PROFILE=<name>`, `make list-containers`
  - Confirmation: `make build PROFILE=<name>` refuses if that profile already has
    a container; nothing here destroys one.
  - Verification: `make list-containers` reports per-engine reachability; the
    ssh engine appears with its own line.
- Remove the engine
  - What this skill runs: `make engine-remove INSTANCE=<name> CONFIRM=remove`
  - Confirmation: The target's own `CONFIRM=remove`, plus this skill's rule:
    report every container `make list-containers` shows on the engine and stop
    for an explicit operator go-ahead before removing.
  - Verification: A fresh `make list-instances` no longer lists the engine; the
    docker context, the forward record, the certificate directory and
    `remote-instances/<name>` are gone.

## Checks

- the instance is the ssh kind
  - Prevents: running an engine-* target against an EC2 instance, whose
    lifecycle belongs to other targets
  - Failure message:
    `instance '<name>' is an ec2 engine; this target only reaches ssh instances`
  - Remedy: Name the EC2 surface the refusal prints:
    `make connect-start INSTANCE=<name>` for reachability,
    `make instance-destroy INSTANCE=<name>` for teardown. Never force one kind's
    target onto the other.
- the manifest is valid
  - Prevents: a typo'd host, user, port or docker_addr becoming a half-working
    engine discovered only at connect time
  - Failure message: the `engine_manifest` field refusal, naming the field and
    the rule
  - Remedy: Fix the named field in `remote-instances/<name>/engine.json`, then
    re-run `make engine-verify INSTANCE=<name>` before anything depends on the
    engine.
- no project container exists on the engine
  - Prevents: `make engine-remove` stranding this project's containers and their
    volumes on an engine that then disappears
  - Failure message:
    `instance '<name>' still holds this project's container(s): <names>`
  - Remedy: Run `make clean PROFILE=<name>` for each profile that
    `make list-containers` shows on the engine (ALLOW_UNPUSHED=1 additionally
    bypasses
    its unpushed-work guard, only on an explicit operator instruction), then
    re-run `make engine-remove INSTANCE=<name> CONFIRM=remove`.
- the operator confirmed the removal
  - Prevents: a typo'd or aborted intent deleting a registration, a context and
    local state in one step
  - Failure message: `engine-remove deletes the engine registration, its docker
    context, its forward and its local state; confirm it: make engine-remove
    INSTANCE=<name> CONFIRM=remove`
  - Remedy: State the exact confirming command, wait for the operator to run it
    deliberately. Never add CONFIRM=remove on the operator's behalf.

## Failure semantics

- `make engine-verify` fails: Report the ssh diagnosis verbatim: the endpoint,
  the local port, and whether the forward never opened (confirm plain ssh
  reachability and the docker destination) or the handshake never answered (the
  daemon behind docker_addr is down). Nothing is left running; the context may
  exist and is reused by the next connect.
- The engine's removal partially fails: Every removal is attempted even after an
  earlier one failed; report each named failure and re-run
  `make engine-remove INSTANCE=<name> CONFIRM=remove` after fixing them. Never
  hand-finish the removal piecemeal while the target exists.
- A fleet mixes kinds: The fleet state/cert surfaces (bucket and cert reporting,
  the instance- ALL=1 targets) refuse naming the first ssh engine. Do not widen
  an ssh-engine request into a fleet run or the reverse; state the refusal and
  act on the one engine asked about.
- The forward drops mid-session: `make connect-refresh INSTANCE=<name>` re-runs
  the recorded command; the ssh diagnosis lives in `rd_engine_diagnosis` and
  never names the AWS path an ssh engine does not have.

## Related skills

- `gd-instance-create`, `gd-instance-fleet`, `gd-instance-destroy`: the
  EC2 kind's provisioning, fleet and teardown (the surfaces the engine-*
  targets deliberately do not touch).
- `gd-container-remote`: driving a container on a remote engine once the
  forward is open; this skill hands over once `make connect-start` has opened
  it.
- `gd-instance-list`: the per-instance validation verdicts, whose
  reachability check an ssh engine answers through this skill's probe.
- `gd-help`: the roster index, when the right surface for a goal is
  unclear.
