---
name: gd-instance-destroy
description: >-
  Destroys one remote instance behind GATE-DESTROY, records the two-part
  precheck (operator confirmation, and the volume verified to hold no unpushed
  work before the confirmation is even requested), then runs make
  instance-destroy and verifies every derived artifact is gone (parameters,
  certificates, context and id on EC2; the engine address record, context and
  certificates on azure and gcp, the five secrets deleted with the instance);
  never destroys on an ambiguous request.
---

# gd-instance-destroy

This skill is the destructive counterpart of `gd-instance-create`, and the
only skill in this roster that reaches `GATE-DESTROY`. The gate's two-part
requirement (spec Section 4.4) is ordered: the work-loss check runs and is
found clean *first*, and only then is the operator's confirmation requested
and recorded verbatim, by the human operator, never on this skill's own
behalf. A confirmation taken before the work-loss evidence exists is not a
confirmation this skill may act on.

Container-level teardown is never this skill's scope: cleaning or rebuilding a
profile's container (`make clean PROFILE=<name>` and
`make rebuild PROFILE=<name>`) belongs to `gd-container-lifecycle`, and an
ambiguous "tear it down" is resolved by stating the boundary and asking which was
meant, never by acting at the smaller scope by default.

## Invocation map

- Work-loss precheck
  - What this skill runs: Invoke `gd-instance-list INSTANCE=<name>` and read its
    `no unpushed work in the volume` check
  - Notes: Must report clean before anything else; a dirty volume stops this
    skill before confirmation is requested.
- Confirm
  - What this skill runs: Present the instance, its recorded address (the EC2
    id, or the VM name from its engine address record), and the clean precheck;
    wait for the operator's explicit confirmation
  - Notes: Recorded verbatim. Silence, an empty answer, or ambiguity is a
    decline.
- Destroy
  - What this skill runs: `make instance-destroy INSTANCE=<name>`
  - Notes: Destroys the instance and cleans up everything Terragrunt does not
    know about, per kind: EC2's Parameter Store parameters, certificates, docker
    context and linked id; azure's engine address record, certificates and
    docker context (the deployment's own resource group dies with
    `terragrunt destroy`, and the vault inside it dies with the group; the state
    store's dedicated group does not); gcp's five Secret Manager secrets, engine
    address record, certificates and docker context. `ALL=1` (fleet)
    additionally requires `CONFIRM=destroy` and belongs to `gd-instance-fleet`.
- Verify
  - What this skill runs: `make list-instances` afterward
  - Notes: The instance is gone from the report, with no orphaned entry for any
    artifact its kind carried: EC2's parameter, certificate, context or id;
    azure's record, certificate, context or VM; gcp's record, certificate,
    context, VM or secrets.
- Bucket roster
  - What this skill runs: `make bucket-list`
  - Notes: The instance's state store survives the destroy by design (the EC2
    bucket, the azure storage account, or the gcp GCS bucket) and this shows it,
    marked orphaned, along with every other store the fleet's template matches.
- State store removal
  - What this skill runs: `make bucket-delete INSTANCE=<name>`
  - Notes: Deletes the instance's state store after purging it (the EC2 bucket's
    versions, the azure account's containers, or the gcp bucket's objects).
    `ALL=1 CONFIRM=delete` clears every store; an operator decision, never this
    skill's.

## Checks

- volume verified clean before confirmation
  - Prevents: destroying the only copy of container-only work
  - Failure message: `gd-instance-list`'s `no unpushed work in the volume` check
    is failing or absent
  - Remedy: Stop. State the commits and `git push origin <branch>` run from
    inside the container as the remedy; destruction is not offered until the
    check is clean.
- confirmation recorded after the precheck
  - Prevents: an autonomous run destroying AWS resources without a recorded,
    informed operator confirmation (AC-4.4, GATE-DESTROY)
  - Failure message: destroy requested with no recorded clean precheck and
    confirmation
  - Remedy: Present both, stop, and wait; proceeding without them is a work-unit
    failure this skill states rather than routes around.
- derived artifacts gone after the run
  - Prevents: a half-destroyed instance reserving a name, prefix or context the
    next `gd-instance-create` cannot reuse cleanly
  - Failure message: `make list-instances` still lists an artifact for the
    destroyed instance: EC2's parameter, certificate, context or id, or azure's
    record, certificate, context or VM, or gcp's record, certificate, context,
    VM or secrets
  - Remedy: Re-run `make instance-destroy INSTANCE=<name>` once and re-verify; a
    residue that survives is reported with the exact artifact named, never
    cleaned by hand.

## Failure semantics

- The precheck is dirty or cannot be obtained: Stop before confirmation is
  requested; name the failing check and its remedy. Never request a confirmation
  this skill could not act on.
- The operator declines or is ambiguous: Report that nothing was destroyed; the
  precheck record is kept for the next attempt. Never proceed on silence.
- `make instance-destroy` exits non-zero: Print the target's own output and
  remedy; run the verification step anyway and report exactly what state the
  instance and its artifacts are in. Never retry silently.
- A gate is reached (Section 4.4): This skill exists at `GATE-DESTROY`: present
  the evidence, stop, never self-approve.
- The operator aborts: Nothing is destroyed; only reads have run.

## Related skills

- `gd-instance-create`: provisions what this skill destroys; the addressing
  both skills derive is `devcontainer_config.instances`' alone.
- `gd-instance-fleet`: the ALL=1 fleet form of destruction, with its own
  `CONFIRM=destroy` requirement.
- `gd-container-lifecycle`: container-level teardown, which a request to
  this skill must never silently degrade into.
