---
name: gd-instance-fleet
description: >-
  Runs one operation across every configured instance at once through the ALL=1
  make targets, whether status, stop, start and (behind its own confirmation)
  destroy, reading make list-instances first and reporting a per-instance result
  table; never widens a single-instance request into a fleet run on its own.
---

# gd-instance-fleet

This skill exists for the moment an operator says "all of them": stopping
every instance before a weekend, starting the fleet on Monday morning, or
reporting live state across the board. The make targets below already
implement the per-instance loop; this skill decides nothing about how to
talk to EC2; it sequences the targets, reads their per-instance results,
and reports one line per instance. `devcontainer_config.instances` owns
discovery, so the set "every configured instance" is always what that module
enumerates, never a list this skill maintains itself.

Fleet runs multiply blast radius, so the asymmetry between read, start and
stop against destroy is stated rather than implied: the first three report
and continue per instance, while `make instance-destroy ALL=1` requires the
target's own `CONFIRM=destroy` and is treated as a Section 4.4 gate: the
operator confirms the fleet, in their own words, before this skill runs it.

## Invocation map

- Report fleet state
  - What this skill runs: `make list-instances`, or `make instance-status ALL=1`
  - Confirmation: None: reads only.
  - Verification: The per-instance table the target prints is the report; this
    skill restates no line it did not read.
- Stop the fleet
  - What this skill runs: `make instance-stop ALL=1`
  - Confirmation: Name every instance the run will stop, then wait for the
    operator's go-ahead.
  - Verification: Each instance's VM reports down in the target's own output:
    EC2 `stopped`, azure `PowerState/deallocated`, gcp `TERMINATED`; an instance
    that fails to stop is reported, never retried silently.
- Start the fleet
  - What this skill runs: `make instance-start ALL=1`
  - Confirmation: Same naming-and-wait as stop.
  - Verification: Each instance's engine agent reports ready in the target's own
    output: the EC2 SSM agent's `Online`, the azure VM agent's `Ready`, or the
    gcp startup script's `general-dev/provisioned` marker.
- Destroy the fleet
  - What this skill runs: `make instance-destroy ALL=1`
  - Confirmation: `CONFIRM=destroy` is the target's own requirement; this skill
    additionally presents the full instance list and stops for an explicit
    operator confirmation, never assumed from silence.
  - Verification: The post-run `make list-instances` shows the instances gone,
    with each kind's derived artifacts cleaned up.

## Checks

- at least one instance is configured
  - Prevents: an ALL=1 run against an empty fleet reading as a success
  - Failure message: no directory under `remote-instances/` is configured
  - Remedy: Report that the fleet is empty and stop; `make instance-init` (via
    `gd-instance-create`) is the remedy for the first instance.
- cloud credentials valid for every instance the fleet spans
  - Prevents: a half-executed fleet run failing midway on one login
  - Failure message: EC2: credentials do not resolve for one of the instances'
    profiles. Azure: `az account show` answers nothing for an azure instance's
    subscription. Gcp: `gcloud auth list` answers with no active account for a
    gcp instance
  - Remedy: EC2: state `aws sso login --profile <profile>` for the failing
    profile, wait for the operator, then re-probe with
    `hostprobe.probe_aws_identity` before running the operation. Azure: state
    `az login`, wait for the operator, then re-probe before running the
    operation. Gcp: state `gcloud auth login`, wait for the operator, then
    re-probe before running the operation.

## Failure semantics

- One instance's operation fails mid-fleet: Report that instance's failure with
  its own remedy and the result for every other instance; continue the remaining
  instances only for read-shaped operations, and stop the run for write-shaped
  ones. Never retry silently.
- A step needs the operator (SSO, confirmation): State the exact command or the
  exact instance list, wait, then re-verify before continuing. Never assume
  silence is consent.
- A gate is reached (Section 4.4): `make instance-destroy ALL=1` is
  `GATE-DESTROY` at fleet scale: present the evidence (every instance, its
  work-loss state), stop, and never self-approve.
- The operator aborts: Instances already operated on stay in their new state,
  reported as such; nothing further runs.

## Related skills

- `gd-instance-create` and `gd-instance-destroy`: the per-instance
  provisioning and destruction this skill scales across the fleet.
- `gd-instance-list`: the per-instance validation verdict this skill's
  status lines summarize.
