# remote-instances

Terragrunt deployment layer for the remote devcontainer instances.

- This directory has no deployment of its own: it is the shared configuration
  every deployment includes, plus one directory per instance.
- The `make help` INSTANCES group drives an instance's whole lifecycle against
  these directories: `make instance-init` scaffolds the one file a new instance
  needs, `make instance-plan` and `make instance-deploy` run the underlying
  Terragrunt against it, `make instance-stop`/`instance-start` power the
  instance's VM (any of the three provisioned kinds), and
  `make instance-destroy` tears it down and cleans up.
- Each instance declares its kind at scaffold time (`CLOUD=azure` selects the
  azure kind, `CLOUD=gcp` the gcp kind), and the kind decides which shared layer
  and which Terraform module the deployment includes.
- For the EC2 kind, that module, and the full input surface it accepts, is
  documented in [`provider/aws/README.md`](../provider/aws/README.md); for the
  azure kind, [`provider/azure/README.md`](../provider/azure/README.md); for the
  gcp kind, [`provider/gcp/README.md`](../provider/gcp/README.md).
- The operations-facing checklists for a team that provisions the instance on
  the requester's behalf, each generated from the same variable surface as its
  module, are [`docs/ec2-requirements.md`](../docs/ec2-requirements.md),
  [`docs/azure-requirements.md`](../docs/azure-requirements.md) and
  [`docs/gcp-requirements.md`](../docs/gcp-requirements.md).
- This document covers neither: it is the reference for the directory layout
  under `remote-instances/` itself, for the one file a new instance requires,
  and for the sizing and state-model decisions the defaults encode.

## What a per-instance directory contains

The module is deliberately separate from its deployments: an instance is
configured by writing an `inputs` block, never by editing the module.

- Adding an instance is `make instance-init INSTANCE=<name>`, which creates a
  directory under `remote-instances/` holding exactly one scaffolded file,
  `terragrunt.hcl`, and nothing else (Section 9).
- The only thing that changes outside the new directory is one appended
  `.gitignore` line that keeps the scaffold local to the checkout (see "No
  instance directory is committed" below).
- The scaffold never deploys and never runs Terragrunt; it only pins a default
  AMI (Canonical's current Ubuntu 24.04 arm64, resolved from SSM unless `AMI=`
  names one), allocates a free CIDR block, and writes the file below for you to
  edit.
- Re-running the target on an existing directory is refused, so scaffolding can
  never silently replace edits already made.

A per-instance directory holds exactly one file, `terragrunt.hcl`, with three
parts. This file is the contract `make instance-init` scaffolds and what a user
edits to change the deployment:

- **`include "root"`**, resolving [`root.hcl`](./root.hcl).
  - It supplies the remote state backend, the derived, reproducible state bucket
    name, the generated AWS provider block and the Terragrunt and engine version
    floors.
  - No per-instance file sets any of those directly.
- **`include "envcommon"`**, resolving
  [`_envcommon/remote-ec2.hcl`](./_envcommon/remote-ec2.hcl).
  - It points `terraform.source` at the module in `provider/aws` and fixes the
    module inputs every instance holds in common: the rootless Docker daemon's
    data root and account, its TLS listener, the apt repository it installs
    from, and the data volume's device name.
  - See that file's own header comment for exactly what is, and is not, fixed
    there and why.
- **An `inputs` block**, supplying only what genuinely differs for this one
  deployment: the instance's identity (`instance_name`, `name_prefix`), its AMI,
  instance type and volume sizes, and whichever `create_*` toggle this
  deployment sets, together with that toggle's companion inputs.
  - The companion inputs are the creation-side CIDRs and availability zone when
    a toggle defaults to `true`, or the replacement identifiers of an existing
    resource when it is set to `false`.

The azure kind scaffolds the same three parts from the azure layers:

- `include "root"` resolving [`root-azure.hcl`](./root-azure.hcl): the azurerm
  backend, the storage account names its side-car carries, the generated
  `azurerm` provider block, the same version floors.
- `include "envcommon"` resolving
  [`_envcommon/remote-azure.hcl`](./_envcommon/remote-azure.hcl), which points
  `terraform.source` at `provider/azure` and fixes the same daemon conventions
  for that cloud.
- An `inputs` block carrying the identity inputs, the azure `location` and
  `vm_size`, the volume sizes, the CIDR blocks, the tags; and, the one edit the
  scaffold cannot make for you, the operator's own Entra object ids under
  `relay_sender_object_ids` and `keyvault_officer_object_ids`, the two grants
  that later let the laptop open the relay's sender half and publish into the
  instance's vault.
- An azure instance never includes `root.hcl` or `_envcommon/remote-ec2.hcl`,
  and an EC2 instance never includes the azure pair: the two roots configure
  different backends, and no instance includes both.

The gcp kind scaffolds the same three parts from the gcp layers:
`include "root"` resolving [`root-gcp.hcl`](./root-gcp.hcl),
`include "envcommon"` resolving `_envcommon/remote-gcp.hcl` (which points
`terraform.source` at `provider/gcp`), and an `inputs` block carrying the
identity inputs in their sanitized RFC1035 form, the gcp `project_id`, `zone`
and `region` (the region derived from the zone), the volume sizes, the CIDR
blocks, and the tags. The gcp root is where the state bucket's name template and
its committed suffix are declared, the two locals
`devcontainer_config.state_store_gcp` parses to compose each instance's
`gdstate-<sanitized>-<digest>` bucket before any Terragrunt command runs; the
same file configures the gcs backend (reading the composed name from the
`.state-store.json` side-car the ensure writes first), generates the empty
`google` provider block, and declares the same version floors the other roots
do. A gcp instance never includes the s3 or azure roots: the three roots
configure three different backends, and no instance includes more than one.

The directory's own name is the instance name (Section 9), but only one artifact
derives from it automatically: `root.hcl` sets `remote_state.config.key` from
`path_relative_to_include()`, the including directory's own path, so the state
key alone is never typed.

- Every other namespaced artifact in the list below is keyed by
  `var.instance_name`, an ordinary module input this layer requires the `inputs`
  block to set by hand.
- `provider/aws/modules/security/main.tf` scopes the inline IAM policy's
  Parameter Store prefix from `var.instance_name`; `E6`'s Docker context and
  certificate directory are documented to derive from the same value.
- The `inputs` block below MUST set both `instance_name` and `name_prefix` to
  the same string as the directory name: nothing in this layer checks that they
  agree, so a directory renamed without also updating `instance_name` silently
  splits the state key, which follows the directory, from the Parameter Store
  prefix and every other instance-keyed artifact, which follow whatever
  `instance_name` was typed, defeating the AC-9.1 namespacing this document
  exists to guarantee.

The instance's AWS region and, where a named credential profile is used for that
instance's SSO login, its profile are not module inputs at all, and no
per-instance file sets them.

- `root.hcl` reads the region from `REMOTE_AWS_REGION`, a hard requirement with
  no default: an unset value aborts the render naming the variable, matching the
  same fail-fast treatment `.devcontainer/remote-docker/lib.sh` gives this
  variable (`rd_require_aws_config`, which names what to set).
- Export `REMOTE_AWS_REGION` (and `REMOTE_AWS_PROFILE`, which the remote targets
  need for `aws sso login` and for the `aws` calls of the transport, the forwards
  and the publish) matching the instance a command targets before running
  Terragrunt against that instance's directory; both variables are the same ones
  `.devcontainer/remote-docker` reads for the same instance, and neither has a
  default there either. The deploy's own `aws` calls (the state bucket probe, the
  status probes) and Terragrunt use the ambient credential chain.
- No `profile` attribute appears anywhere in this layer's own configuration: the
  backend, the generated provider and the account lookup all resolve credentials
  from the same ambient AWS SDK chain, so the account a bucket name embeds and
  the account that creates and writes it can never diverge (`root.hcl`'s own
  header comment covers this in full).

An azure instance carries no `REMOTE_AWS_REGION` requirement at all.

- Its placement is the `location` input the scaffold wrote into its
  `terragrunt.hcl`, which `devcontainer_config.state_store` reads from that file
  when it composes the state store.
- Its credentials resolve from the ambient `az login` the same no-profile way:
  the subscription that composes the storage account's digest and the
  subscription that writes state are the same ambient lookup (`root-azure.hcl`'s
  own header comment covers this).

## An example per-instance file

```hcl
# remote-instances/EXAMPLE-devcontainer-remote/terragrunt.hcl
include "root" {
  path = find_in_parent_folders("root.hcl")
}

include "envcommon" {
  path = "${dirname(find_in_parent_folders("root.hcl"))}/_envcommon/remote-ec2.hcl"
}

inputs = {
  instance_name = "EXAMPLE-devcontainer-remote"
  name_prefix   = "EXAMPLE-devcontainer-remote"

  ami           = "ami-EXAMPLE00000000"
  instance_type = "t3.large"

  root_volume_size_gb = 50
  data_volume_size_gb = 100

  vpc_cidr           = "10.0.0.0/16"
  subnet_cidr        = "10.0.1.0/24"
  availability_zone  = "us-east-1a"
  egress_cidr_blocks = ["0.0.0.0/0"]

  tags = {
    Environment = "EXAMPLE"
  }
}
```

This is the `create_network = true` (the default) case: `vpc_cidr`,
`subnet_cidr` and `availability_zone` are the creation-side companions of that
toggle.

- Reusing an existing network instead (`create_network = false`) replaces all
  three with `vpc_id` and `subnet_id`, the `vpc_id` and `subnet_id` outputs of a
  prior deployment of this module (AC-10.11).
- The same substitution applies to `create_security_group` and `create_iam_role`
  and their own replacement inputs.
- `provider/aws/README.md` carries the full input reference, including every
  validation message a missing or misplaced value produces, and both worked
  examples (new network, reused network) this file's two variants are drawn
  from.

## Artifacts namespaced by instance name

An instance name keys every artifact below. Adding a second instance under a
different directory whose `inputs` block also sets `instance_name` and
`name_prefix` to that new directory's name produces none of these values in
common with the first, with no edit to either existing directory or to the
shared configuration.

- The state key follows the directory automatically.
- Every other artifact follows `var.instance_name` because the new directory's
  `inputs` block was written to match, not because this layer enforces that
  agreement:

- Terragrunt directory
  - Pattern: `remote-instances/<name>/`
  - Owned by: This layer
- State key
  - Pattern: `<name>/terraform.tfstate`
  - Owned by: This layer (`root.hcl`, derived via `path_relative_to_include()`)
- Docker context
  - Pattern: `<repo-slug>-<name>` (`general-dev-<name>` in this repository)
  - Owned by: `E6`
- Parameter prefix
  - Pattern: `/devcontainer/<name>/`
  - Owned by: The security submodule's inline IAM policy (`provider/aws`),
    scoped from `var.instance_name`
- Certificates
  - Pattern: `$DOCKER_CONFIG/certs/<name>/`, or `~/.docker/certs/<name>/` when
    `DOCKER_CONFIG` is unset
  - Owned by: `E6`
- Recorded EC2 id
  - Pattern: `<certs-root>/<name>/instance-id`, the same directory the
    certificates live in
  - Owned by: `E6` (`make instance-link` writes it; `make instance-deploy`
    records the applied id automatically)
- Local forwarded port
  - Pattern: Allocated per instance, recorded, never a fixed number
  - Owned by: `E6`
- Relay address record (azure)
  - Pattern: `<certs-root>/<name>/engine-address.json`, beside the certificates:
    relay namespace, hybrid connection, VM name and resource id, resource group,
    vault name and URI, location
  - Owned by: `E6` (`make instance-deploy` writes it from the Terragrunt
    outputs; the relay transport and the vault surfaces read it)
- Engine address record (gcp)
  - Pattern: `<certs-root>/<name>/engine-address.json`, beside the certificates:
    instance name, zone, project id, region, secrets prefix, state bucket
  - Owned by: `E6` (`make instance-deploy` writes it from the Terragrunt
    outputs; the IAP transport and the Secret Manager surfaces read it)
- Secret Manager secrets (gcp)
  - Pattern: `<name-prefix>-tls-server-key`, `-tls-server-cert`, `-tls-ca`,
    `-tls-checksum`, `-shell-env` in the deployment's project,
    read by the VM's service account alone
  - Owned by: The platform unit (`provider/gcp/modules/platform`), from
    `var.name_prefix`
- Key Vault (azure)
  - Pattern: `<name-prefix>-vault` in the deployment's resource group, carrying
    the instance's published TLS material and configuration secrets
  - Owned by: The platform unit (`provider/azure/modules/security`), from
    `var.name_prefix`
- State store (azure)
  - Pattern: One storage account per instance in `rg-<name>-state`, name
    composed by `devcontainer_config.state_store` from the template and suffix
    `root-azure.hcl` declares
  - Owned by: The state store's ensure, run before any Terragrunt command
- State store (gcp)
  - Pattern: One `gdstate-<sanitized>-<digest>` bucket per instance in the
    deployment's project, name composed by `devcontainer_config.state_store_gcp`
    from the template and suffix `root-gcp.hcl` declares
  - Owned by: The state store's ensure, run before any Terragrunt command

- The docker context item's Pattern is `<repo-slug>-<name>`,
  `devcontainer_config.repo.repo_slug` (derived from the git remote's URL)
  prepended to the instance name, never a literal, so a fork of this repository
  under a different name gets its own, non-colliding prefix without editing any
  of this list's owners.
- `general-dev-<name>` above is this repository's own worked example, not a
  fixed pattern to copy into a fork.
- The certificates item's on-disk material root and this list's addressing value
  are the same derivation, `devcontainer_config.instances.certs_root`, from
  which `devcontainer_config.certs.DEFAULT_CERTS_ROOT` is sourced, so an
  operator who has set `DOCKER_CONFIG` never has certificates written under one
  directory while this list points at another.

"Owned by" above names what creates or manages each artifact at runtime
(Terragrunt, the security submodule's inline IAM policy, `E6`'s transport and
certificate modules).

- The EC2 items are an EC2 instance's set, the azure items an azure engine's,
  the gcp items a gcp engine's, and the directory, context, certificate and
  forwarded-port items every kind shares.
- Deriving the value programmatically, turning an instance name into any one of
  these strings or paths, is a separate concern owned by exactly one Python
  module:
  `.claude/plugins/devcontainer/scripts/devcontainer_config/instances.py`.
- A script or skill that needs one of these values calls into that module (or
  shells out to its `resolve-instance` entry point) instead of recomputing the
  pattern above independently; recomputing it a second time is exactly the drift
  this list exists to prevent.

## Choosing which instance a command acts on

Every make target that reaches an instance without naming a container accepts
`INSTANCE`:

```sh
INSTANCE=personal make connect-start
INSTANCE=personal make instance-status
INSTANCE=personal make push-secrets
```

A target that acts on a container takes `PROFILE=<name>` instead, and the
profile's `engine` field, `{"instance": "personal"}`, names the instance
([profiles.md](../docs/profiles.md#selecting-a-profile)).

The name is resolved once per invocation, by
`devcontainer_config.cli resolve-instance`, which owns the resolution order:

- An explicit `INSTANCE` wins.
- Otherwise `DEFAULT_REMOTE_INSTANCE`.
- Otherwise a sole configured instance.
- With several configured and no selector, the command stops and names them
  rather than picking one.

Resolution deliberately does not happen when `make` parses this file. It shells
out, and doing it at parse time would run on every invocation, including
`make help` in a checkout with no instances configured at all.

If resolution fails, the error names both remedies:

```sh
INSTANCE=<name> make <target>          # name one for this command
export DEFAULT_REMOTE_INSTANCE=<name>  # or set a default for the shell
```

`make list-instances` shows what is available.

## Seeing what is configured

`make list-instances` lists every instance under `remote-instances/` with its
live state, one line per instance:

```text
INSTANCE  STATE    ID               PARAMS  CERTS  FORWARD  CONTEXT
acme      running  i-0abc123def456  yes     yes    49231    general-dev-acme
sandbox   stopped  -                no      no     -        absent
```

- A dash means the probe could not answer, whether for no recorded id yet, no
  certificate material yet, or an AWS or docker surface that did not reply,
  rather than a confirmed no.
- A failed probe is also reported on stderr, one line per instance, and the
  command exits non-zero when any instance's probes failed.
- `PARAMS` and `CERTS` are the same status probes `make instance-deploy`
  consults before it decides which trust-chain steps still need to run.
- `FORWARD` is the local port the instance's docker context records, so one
  listing shows at a glance which engines have forwards open.
- `make instance-status INSTANCE=<name>` renders the same line for one instance;
  `ALL=1` covers every instance.
- The underlying cli subcommands
  (`python3 -m devcontainer_config.cli instance-list` / `instance-status`)
  accept `--json` for one single-line JSON object per instance.

## Sizing: the default instance type

- `make instance-init` scaffolds `instance_type = "c8g.xlarge"`: 4 vCPU and 8
  GiB on Graviton4, the cheapest 4 vCPU / 8 GiB ARM instance in us-east-1,
  priced at roughly $0.12 per hour.
- That is the default for a real engine, the size a project's day-to-day
  container, image builds and test runs fit in without tuning.
- For a throwaway engine that only proves a pipeline works, the scaffold's
  comment names `t4g.medium` as the proven cheapest size.
- Sizes below it (2 GiB, `t4g.small`) OOM during devcontainer image builds,
  which is why the floor sits where it does.
- The input is an ordinary `inputs` entry: edit it in the instance's own
  `terragrunt.hcl` and apply the edit with
  `make instance-deploy INSTANCE=<name>`.

## Remote state: one store per instance

Every instance owns its own remote-state store, one per instance per kind.

- For the EC2 kind, `root.hcl` derives the bucket's name
  (`tg-state-<instance-name>-<region>-<account-id>-<suffix>`) from the instance
  name (the including directory), the region in `REMOTE_AWS_REGION`, the AWS
  account and a committed suffix, so an instance computes its own bucket's name
  without any per-instance file naming it.
- For the azure kind, `root-azure.hcl` declares the name template and a
  committed suffix, and `devcontainer_config.state_store` composes the storage
  account's name from them.
- The composition sanitizes the instance component to azure's
  lowercase-alphanumeric law, disambiguates it with a deterministic digest, and
  places it in one dedicated `rg-<instance>-state` resource group, so it
  outlives the deployment's own resource group cleanly.
- For the gcp kind, `root-gcp.hcl` declares the name template
  (`gdstate-<instance>`) and a committed suffix, and
  `devcontainer_config.state_store_gcp` composes the bucket's name from them:
  the instance component through the gcp name sanitizer, disambiguated by a
  digest of the instance, zone, project and suffix, in the project the
  deployment targets.
- The state *key* inside any of the three stores is `<name>/terraform.tfstate`,
  derived from the instance directory's own path, so two instances never share a
  store or a state key.

- Terragrunt bootstraps the bucket itself, with versioning, encryption and TLS
  enforcement included, the first time the instance runs a command with backend
  bootstrapping, which every Terragrunt-running make target does on your behalf
  (`make instance-plan`'s help line names this).
- The azure store is ensured the same way (resource group, storage account and
  its `tfstate` container, each probed before it is created), because the
  azurerm backend has no bootstrap form of its own.
- The gcp store is ensured the same way again (the bucket, probed before it is
  created with uniform bucket-level access), because the gcs backend has no
  bootstrap form of its own either.

The store stands outside the instance lifecycle:

- `make instance-destroy` removes the instance's Parameter Store parameters,
  docker context, certificates and recorded id (the azure kind: its address
  record, context and certificates; the deployment's resource group dies with
  `terragrunt destroy`, the state group does not).
- Its state *key* survives the destroy (the record of what existed), and the
  store is never touched.
- Two targets manage the stores instead: `make bucket-list` shows every store
  the fleet's template matches, marking the ones a configured instance owns, and
  `make bucket-delete INSTANCE=<name>` purges every version and deletes one.
- `ALL=1` deletes every store and additionally requires `CONFIRM=delete`. That
  one is worth pausing over, since it takes every instance's whole state history
  with it.
- The surfaces are per kind: an all-EC2 fleet answers to the aws CLI, an
  all-azure fleet to the az CLI, an all-gcp fleet to the gcloud CLI.
- A fleet mixing the kinds is refused naming them.

## The make targets, and the Terragrunt underneath them

Every instance-* target acts on one instance (`INSTANCE=`) or, with `ALL=1`,
every configured instance, running the underlying tooling in that instance's own
directory.

- `make instance-plan` runs `terragrunt plan` and never applies.
- `make instance-deploy` runs validate, a guarded plan, apply and the follow-up
  converge steps.
- `make instance-destroy` runs `terragrunt destroy` and then cleans up
  everything Terragrunt does not know about.
- The underlying mechanism, should you need it directly, is ordinary Terragrunt
  in the instance's directory: `cd remote-instances/<name>`, export
  `REMOTE_AWS_REGION` (the same hard-required variable every make target
  demands), then `terragrunt init`, `plan`, `apply` or `destroy`.
- The make targets exist so the sequence, its guards (the replacement refusal in
  deploy, the `ALL=1` destroy confirmation) and the cleanup that must follow a
  destroy are not re-typed from memory.

## Reusing an existing network: `create_network = false`

An operations team that already owns a VPC does not have to let this module
build another one.

- Setting `create_network = false` switches the root module from creating a
  network to attaching to one.
- The compute and security submodules are unchanged either way: identifiers are
  passed in, never looked up.

Turning the toggle off makes two inputs required that are otherwise unused:

- `vpc_id`
  - Required when: `create_network = false`
  - Why: The security group is created in this VPC
- `subnet_id`
  - Required when: `create_network = false`
  - Why: The instance is launched into this subnet

**The refusal happens at plan time, and it names the input that is missing.**

- This is deliberate: a missing identifier surfaces before anything is created,
  and the message says which one rather than failing generically at apply.
- With neither supplied, the plan reports both:

```text
Error: Invalid value for variable
  var.vpc_id is null
  var.vpc_id is required when var.create_network is false: supply the ...
  var.subnet_id is null
  var.subnet_id is required when var.create_network is false: supply the ...
```

Supply `vpc_id` alone and the plan still refuses, naming only `subnet_id`.

- A deployment in this mode creates no networking resource at all.
- Against the same module, a network-creating deployment plans 13 resources and
  a network-reusing one plans 8: the VPC, internet gateway, subnet, route table
  and route-table association are simply absent.
- What remains is the instance, its data volume and attachment, the security
  group, and the IAM role, inline policy, managed-policy attachment and instance
  profile.

Attaching does not adopt.

- A second deployment placed into a first deployment's network leaves that first
  deployment's state alone, and re-planning it after the second one applies
  reports `No changes.`
- The two remain separate deployments that happen to share a network, each with
  its own state key, docker context, parameter prefix, certificate directory and
  forwarded port, as described under "Artifacts namespaced by instance name"
  above.

## No instance directory is committed

No instance directory exists in this repository, and none is added by this
document.

- Under the resolution order in Section 4.1.1, a single directory under
  `remote-instances/` becomes the implicit default for every remote make target
  once `INSTANCE` and `DEFAULT_REMOTE_INSTANCE` are both unset.
- Committing one here would hand every fresh clone a default instance belonging
  to somebody else, with a name they did not choose and a region they may not
  use.
- An empty `remote-instances/` directory on a remote backend fails too, with a
  non-zero exit.
- A scaffold of your own stays out of git the same way: `make instance-init`
  appends `remote-instances/<name>/` to the repository `.gitignore`, so the
  directory never appears in `git status`.
- Promoting a deployment into tracked scope means deleting that appended line
  and committing the directory deliberately.
- The file above is not copied from this document, either:
  `make instance-init INSTANCE=<name>` scaffolds it, honoring the contract
  described here (the two includes, and an `inputs` block carrying only what
  genuinely differs for the one deployment), and `gd-env-setup-remote` performs
  the same provisioning and certificate steps while verifying each one.
- A developer edits the scaffolded file afterwards; nobody types the whole file
  from the example.
