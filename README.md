# general-dev

A reusable devcontainer platform: one repository that creates and manages one to
many separate development containers, whether on this laptop's Docker engine, on
remote EC2 engines, on SSH engines, on Azure engines, on GCP engines, or on any
mix of them at once. The projects you work on are cloned inside the workspace as
plain nested repositories.

What that buys you, and why you would use it:

- **One container per profile, five kinds of engine.** A profile is a JSON file
  of names, kept in a profiles repository of your own, that says what one
  container is built with: [docs/profiles.md](docs/profiles.md).
  - Build one with `make build PROFILE=<name>`; the profile's `engine` field
    picks the engine, so parallel terminals never switch the docker context
    underneath each other.
  - List every profile and its container with `make profile-list`, and every
    container on every engine at once with `make list-containers`.
- **Work survives the laptop.** Every container works in its own clone of this
  repository, in a volume on its engine. Remote containers live on an engine
  reached over the network, and keep running through sleeps, restarts and
  offline stretches.
  - **EC2 engine.** Reached through an SSM port forward carrying the docker API
    under mutual TLS. No key pair and no host access, by design.
  - **SSH engine.** Reached through a managed ssh local forward.
  - **Azure engine.** Reached through an Azure Relay hybrid connection the VM
    dials out to; no inbound ports, no public IP, and no SSH anywhere, by
    design.
  - **GCP engine.** Reached through an IAP TCP forward the gcloud CLI opens; no
    external IP, no SSH, and the only ingress rule admits Google's IAP range to
    the daemon port, by design.
  - On every path, `make exec PROFILE=<name>` opens a shell in a container, as
    the container user: the only shell this workspace offers.
- **Every operation is automated.** The whole lifecycle for engines and
  containers alike runs through make targets, one command each.
  - Engines: provisioning, certificates, secrets, power, teardown.
  - Containers: building, naming, starting, stopping, checking, fleet
    operations, teardown.
  - `make help` lists them all. The `gd-*` skills drive the same targets when an
    agent runs them for you.

## Contents

- [Quick start, local](#quick-start-local)
- [Quick start, remote](#quick-start-remote)
- [The opencode MCP servers](docs/opencode.md#the-mcp-servers)
- [Daily use](#daily-use)
- [Working on projects](#working-on-projects)
- [Conveniences](#conveniences)
- [Caveats](#caveats)
- [Layout](#layout)

## Quick start, local

- The local engine is the laptop's own Docker (OrbStack).
- A container is the container of one profile. Get your profiles repository
  and point `GD_PROFILES_DIR` at the clone once per machine
  ([step 4 of the runbook](docs/environment-setup.md#4-get-the-profiles-repository)).
- The container works in a clone of this checkout, in a volume made when it is
  built, unless the profile pins a `tool_ref`, which clones origin at that ref
  on every engine ([A pinned
  `tool_ref`](docs/devcontainer.md#a-pinned-tool_ref)). The commits reachable
  from the checked-out branch are in that clone whether or not they are pushed;
  an edit that is not committed is not, and a branch that is only on this Mac is
  not. What is done in the container reaches this checkout through git.

**The make route, in the order they are run:**

```sh
# create the two gitignored config files from examples
make init
# a new profile, written as a copy of one that exists; edit the copy,
# then commit it in the profiles repository
make profile-init PROFILE=<name> FROM=<existing>
# store each keychain secret the profile names
make creds-init PROFILE=<name>
# check this Mac has everything the profile names, with the fix for each gap
make profile-validate PROFILE=<name>
# build, run postCreate, push the profile
make build PROFILE=<name>
# open VS Code attached to the container
make reopen PROFILE=<name>
```

- `make profile-init PROFILE=<name> FROM=<existing>` copies a profile that
  exists. A new profiles repository holds none, so its first profile is
  written by hand and committed:
  [The first profile](docs/profiles.md#the-first-profile).
- Two optional keys of the profile choose what its image holds: `bundles` the
  tools it installs on top of the core
  ([`bundles`](docs/profiles.md#bundles)), and `tool_ref` the release of this
  repository it is built from ([`tool_ref`](docs/profiles.md#tool_ref)). A
  profile that sets neither is built from this checkout.
- Before `make creds-init PROFILE=<name>`, commit the profile on a branch of
  the profiles repository: a selection stops with `has no commit yet` for a
  folder no commit has touched. Before `make build PROFILE=<name>`, replace
  every `<PLACEHOLDER>` in the files `make init` created, and save the profile
  through a pull request titled `feat(<name>): add the profile`. The first
  profile of a new profiles repository is saved by pushing its branch instead,
  since there is nothing to open a pull request against
  ([The first profile](docs/profiles.md#the-first-profile)).
- Coming from a release before profiles: [Upgrading from before
  profiles](docs/environment-setup.md#upgrading-from-before-profiles).
- Containers built before bundles were recorded, by any release before 1.1.0,
  need one rebuild: [A container built before bundles were
  recorded](docs/environment-setup.md#a-container-built-before-bundles-were-recorded).
- On release 1.0.0 and removed an account from a profile: [A token revoked by
  release 1.0.0](docs/environment-setup.md#a-token-revoked-by-release-100).
- In the container, run `claude`, then `/login`, once per container.

Once per machine rather than once per container:

```sh
make keybindings      # Shift+Enter = newline in VS Code terminals
```

- Keybindings are resolved by the VS Code window, which runs on your machine
  even when the workspace is a container, so this one step cannot come from
  `devcontainer.json`; reload the window afterwards.

**The skill route:** `gd-env-setup-local` prepares this machine, checking each
host tool and stating any command it cannot run itself, `gd-profile-create`
writes the profile, and `gd-container-local` builds and opens the container. Both
routes reach the same container the make targets produce.

Deeper on each step:

- The full ordered runbook, fresh machine to verified container with one
  verification per step: [docs/environment-setup.md](docs/environment-setup.md)
- Describing one container, its GitHub accounts, secrets, AWS profiles and agent
  provider, in a single `profile.json`: [docs/profiles.md](docs/profiles.md)
- Every configuration value of the two private files, the macOS/Linux/WSL
  differences, and how to have an agent fill them out:
  [docs/environment-files.md](docs/environment-files.md)
- Behind a corporate proxy, the host-side proxy helpers:
  [nix-family-os](.devcontainer/nix-family-os/README.md) (Windows/WSL:
  [wsl-family-os](.devcontainer/wsl-family-os/README.md))

## Quick start, remote

Four kinds of remote engine, one workflow shape each: three kinds this
repository provisions with no SSH anywhere (EC2 through an SSM port forward,
Azure through the relay the VM dials out to, GCP through an IAP forward), and
general SSH, the only kind that uses SSH.

- The three provisioned clouds share one route below; SSH has its own.
- All four clone the workspace into a volume on the engine, and all four keep
  the container running after you disconnect.
- A container runs on one of them when its profile's `engine` field is
  `{"instance": "<project>"}`; the profile is created, validated and saved as in
  the local route.

### The cloud engines

The three provisioned clouds share one route, in the order they are run:

```sh
# scaffold remote-instances/<project>/terragrunt.hcl; edit its inputs
# where the list below says so
make instance-init INSTANCE=<project> CLOUD=<azure|gcp> \
  <per-cloud inputs, list below>
# converge: provision, record the engine address, trust chain where
# missing, push secrets
make instance-deploy INSTANCE=<project>
# a profile on that engine: copy one, set its engine field to
# {"instance": "<project>"}, then validate and save it
make profile-init PROFILE=<name> FROM=<existing>
# open the cloud forward as a background daemon, clone into a volume on the
# engine, build, run postCreate, push the profile, open VS Code
make up PROFILE=<name>
# a shell inside the container
make exec PROFILE=<name>
```

- EC2
  - `instance-init` form: `make instance-init INSTANCE=<project>`, no `CLOUD=`
    and no cloud inputs
  - Cloud CLI prerequisite: aws CLI v2 and session-manager-plugin
  - What `instance-deploy` provisions: the instance; records its EC2 id; the
    trust chain where missing; pushes the secrets
  - The one thing you edit or know: edit the instance type, volume sizes,
    availability zone and tags; set `REMOTE_AWS_REGION` and `REMOTE_AWS_PROFILE`
    before `instance-deploy` (env, no default)
- Azure
  - `instance-init` form:
    `make instance-init INSTANCE=<project> CLOUD=azure LOCATION=<location>`
    (`VM_SIZE=` optional)
  - Cloud CLI prerequisite: azure CLI (`brew install azure-cli`), logged in with
    `az login`
  - What `instance-deploy` provisions: the resource group, vnet and subnet, the
    VM, its Key Vault, the relay namespace and hybrid connection, and the state
    storage; records the relay address
  - The one thing you edit or know: add your Entra object ids to
    `relay_sender_object_ids` and `keyvault_officer_object_ids`: the one edit
    the scaffold cannot do for you, because they name you; the relay listener
    idles out after fifteen minutes
- GCP
  - `instance-init` form: `make instance-init INSTANCE=<project> CLOUD=gcp
    PROJECT=<project-id> ZONE=<zone>` (`VM_SIZE=` optional)
  - Cloud CLI prerequisite: gcloud CLI (`brew install google-cloud-sdk`), logged
    in with `gcloud auth login`
  - What `instance-deploy` provisions: the state bucket, the VPC with the
    IAP-only ingress rule, Cloud Router and NAT, the VM, the service account and
    the five secrets; records the engine address
  - The one thing you edit or know: the zone derives the region and `VM_SIZE`
    defaults to `e2-standard-2`; nothing else to edit

- `make instance-init` writes the one file a new instance needs and never
  deploys; `make instance-deploy` applies it, is safe to re-run, and prints the
  two commands that follow when it finishes: `make profile-init PROFILE=<name>
  FROM=<existing>`, for when no profile names the instance yet, then
  `make up PROFILE=<name>`.
- Common build prerequisites, on the laptop: docker CLI and git; for `build` and
  `rebuild` additionally the devcontainer CLI, which `make devcontainer-cli`
  installs at the version the Makefile pins, and python3. `up` and `reopen`
  also need `jq`; a build alone does not. A build of a profile that sets
  `tool_ref` needs the coreutils `timeout` (`gtimeout` after
  `brew install coreutils` on macOS), as do `make test` and `make coverage`
  ([A pinned `tool_ref`](docs/devcontainer.md#a-pinned-tool_ref)). Missing tools
  fail fast with the install command.
- `make reopen PROFILE=<name>` opens the window attached to the container; the
  same step is the way back after any disconnect, the container never stopped
  (`shutdownAction: "none"`).
- The transport, the same shape on all three: each engine's port forward carries
  the docker API under mutual TLS, and nothing listens for inbound connections
  beyond the engine's own guarded path.
  - EC2: the daemon binds its TLS port to loopback and the only route to it is
    the SSM port forward, authenticated by IAM; the certificate authenticates
    the client and IAM authorizes the session; host access does not exist, by
    design.
  - Azure: the daemon binds its TLS port to loopback and the only route is the
    relay hybrid connection the VM dials out to; Entra ID authorizes the sender
    half, and mutual TLS then authenticates the docker client at the daemon; no
    public IP, no inbound rule, and no SSH anywhere, by design.
  - GCP: IAP is the SSM analog, Google's proxy that dials the VM's internal
    address after your gcloud identity passes IAM, so the forward is your own
    gcloud CLI process, and nothing listens for inbound connections from outside
    the VPC.
    - The daemon binds every interface as rootless mTLS, because the forward
      terminates on nic0; the boundary is the VPC's single ingress rule,
      `35.235.240.0/20` to the daemon port.
    - IAP is free; its idle sessions drop at roughly an hour and reestablish
      automatically, and gcloud owns the reestablishment; no external IP, no
      SSH, and no bastion anywhere, by design.
- The skill route, per cloud: `gd-env-setup-remote` (EC2), `gd-env-setup-azure`
  (azure) or `gd-env-setup-gcp` (GCP), each performing the same provisioning and
  certificate steps and verifying each one before continuing;
  `gd-cert-lifecycle` owns certificate renewal afterward, and `gd-instance-list`
  validates which engine is active. The full roster:
  [docs/skills.md](docs/skills.md).

Deeper on each step:

- The transports and the daily connect/disconnect workflow: [remote-docker
  README](.devcontainer/remote-docker/README.md)
- The runbook's remote paths: [environment-setup.md](docs/environment-setup.md),
  "Remote engines" and its per-cloud subsections ("The ssh engine path", "The
  Azure engine path", "The Google Cloud engine path")
- Provisioning by hand: EC2 IAM, network and user data in
  [docs/ec2-requirements.md](docs/ec2-requirements.md); azure network, identity
  and relay in [docs/azure-requirements.md](docs/azure-requirements.md); GCP
  network, security and IAM in
  [docs/gcp-requirements.md](docs/gcp-requirements.md)
- The Terraform modules and their full input surfaces:
  [provider/azure/README.md](provider/azure/README.md),
  [provider/gcp/README.md](provider/gcp/README.md)
- Instance architecture and the state model:
  [remote-instances/README.md](remote-instances/README.md)

### General SSH

Works against any endpoint where `ssh <user>@<host> docker version` can answer:
a Linux daemon through its socket, or Windows through Docker Desktop's exposed
TCP endpoint.

**The make route, in the order they are run:**

```sh
# declares the engine (engine.json); PORT= and DOCKER_ADDR= optional
# (defaults: 22 and the Linux docker socket; a Windows endpoint needs
# DOCKER_ADDR=tcp://localhost:2375)
make engine-init INSTANCE=<name> HOST=<host> USER=<user>
# one-shot proof: ssh forward opens, docker handshake answers, forward
# closes
make engine-verify INSTANCE=<name>
# a profile on that engine: copy one, set its engine field to
# {"instance": "<name>"}, then validate and save it
make profile-init PROFILE=<profile> FROM=<existing>
# open the forward as a background daemon, clone into a volume on the
# engine, build, run postCreate, push the profile, open VS Code
make up PROFILE=<profile>
# a shell inside the container
make exec PROFILE=<profile>
```

- No AWS involvement: configuration seeds into the workspace volume at build
  time, and credentials arrive by the hostcreds push over the same forward.

**The skill route:** `gd-engine-ssh` drives the whole ssh-engine lifecycle, from
`engine-init` through build, verifying each step.

Deeper on each step:

- Platform guidance (Linux socket vs the Windows TCP requirement):
  [environment-setup.md, "The ssh engine path"](docs/environment-setup.md)
- Engine architecture and the daily workflow: [remote-docker
  README](.devcontainer/remote-docker/README.md)

## Daily use

- `make profile-list`: every profile with the state of its container, on every
  engine
- `make up PROFILE=<name>`: from any state: refresh the forward (remote), build
  or start as needed, push the profile into a container that exists, open VS
  Code
- `make reopen PROFILE=<name>`: open the container's window, attached by its
  name and engine
- `make status`: the active engine's backend, every container, image and volumes
- `make list-containers`: every engine at once, one row per container this
  project owns
- `make stop PROFILE=<name>` / `make start PROFILE=<name>` /
  `make restart PROFILE=<name>`: lifecycle; the checkout is untouched
- `make profile-diff PROFILE=<name>`, then `make push-creds PROFILE=<name>`:
  make a running container match its edited profile, with no rebuild
- `make check PROFILE=<name>`: on every engine, report uncommitted changes,
  branches with no upstream and unpushed commits in every repository of the
  workspace
- `make clean PROFILE=<name>` / `make rebuild PROFILE=<name>`: destroy / destroy
  and build again, each behind the [unpushed-work
  guard](docs/devcontainer.md#guarding-unpushed-work); [what each removes and
  keeps](docs/devcontainer.md#one-container-for-each-profile), and what they do
  when [a volume is left with no
  container](docs/devcontainer.md#a-volume-with-no-container)
- `make exec PROFILE=<name>`: a shell inside the container, the only shell
  available
- `make cert-status`: client and CA expiry per instance
- `make disconnect`: point docker back at the local engine

- The targets that act on a container take `PROFILE=<name>`, and the profile
  names the engine; `make status` and `make list-containers` need none.
- The lifecycle targets also take `ALL=1` in place of `PROFILE` for the fleet
  form, one engine after the other, and the fleet form of `clean` requires
  `CONFIRM=destroy`.
- `ENGINE=local` or `ENGINE=<instance-name>` addresses one engine for a target
  that takes no profile, without switching the context other terminals share:
  [environment-setup.md](docs/environment-setup.md)'s "Working with several
  engines at once".

Terminals inside the container open in a shared tmux session, so a Claude
session or long build survives closing VS Code. `tm-help` in the container lists
the commands and key bindings.

## Working on projects

```sh
# inside the (local or remote) devcontainer. The workspace is the same path
# in every container, whatever the folder of the checkout is called.
cd /workspaces/general-dev/repos
git clone https://github.com/<org>/<your-project>
git clone https://github.com/<org>/<another-project>
```

- Each clone shows up as its own repo in Source Control the moment you clone it,
  with nothing to add anywhere, even though `repos/` is gitignored.
- Containers of different profiles are separate: each has its own clone and its
  own volume, so a project cloned into one is not in another.

How VS Code discovers nested repositories, and what postCreate writes to make
clones under clones visible: the Definition section of
[devcontainer.md](docs/devcontainer.md).

## Conveniences

- `ccd`, `claude --dangerously-skip-permissions`
- `ccdr`, `claude --dangerously-skip-permissions --resume`
- opencode, installed by postCreate (no devcontainer feature ships it): a
  generic install against the neutral committed config, no vendor default, with
  the providers optional and toggleable and the full provider, MCP and
  agent-harness story in [docs/opencode.md](docs/opencode.md).
  - The z.ai coding plan's GLM 5.3 flagship and GLM 5.3 Flash are one example of
    what a toggle can enable; each enabled provider reads its key at request
    time through the `{env:ZAI_API_KEY}` or `{env:OPENROUTER_API_KEY}`
    interpolation, supplied by the hostcreds startup block, never committed and
    never in `shell.env`.
- The skills suite: `make skills-install`, `make skills-remove` and
  `make skills-list` wire, unwire and report this repo's `.agents/skills` roster
  in opencode on this Mac, selected by `AGENT=opencode|claude|both` and
  `SCOPE=global|project|runtime`.
  - For example, `make skills-install AGENT=opencode SCOPE=global` symlinks the
    roster into `~/.config/opencode/skills`.
  - Claude Code installs the released plugin instead; see
    [docs/skills.md](docs/skills.md).
  - Symlinks, never copies.
- `make verify-container PROFILE=<name>` re-checks inside the container each
  item the profile declares, naming each failure and never a value.
- One remote engine per project under `remote-instances/`, matching the
  quick-start list's item per cloud: `make instance-init` scaffolds,
  `make instance-deploy` converges, `make instance-stop`/`make instance-start`
  power and `make instance-destroy` retires, for the EC2 kind, the azure kind
  and the gcp kind alike; `make list-instances` shows every instance's live
  state.
  - The SSH kind, any machine reachable over SSH that runs Docker (a Linux
    daemon through its socket or a TCP endpoint, or Windows through Docker
    Desktop's exposed TCP endpoint), is declared by a
    `remote-instances/<name>/engine.json` manifest with no AWS behind it, and
    scaffolded, verified and removed with `make engine-init`,
    `make engine-verify` and `make engine-remove`.
- Claude Code calls the provider the profile names, through one committed
  template for each provider, `.devcontainer/claude-providers/<provider>.json`,
  which a push writes as the container's managed settings; the providers, the
  once-per-container login and the model mapping of the GLM providers are in
  [docs/devcontainer.md](docs/devcontainer.md#claude-code).
- Shift+Enter inserts a newline in every VS Code terminal, tmux or not, once
  `make keybindings` has run on the machine.
- Python 3.14, Node 25 and docker-in-docker are in every image, by devcontainer
  features. The AWS CLI, the Azure CLI, kubectl + helm (minikube removed) and
  Terraform are there by bundle, which the profile's `bundles` key chooses
  ([`bundles`](docs/profiles.md#bundles)).

## Caveats

- This repo's `.devcontainer` is self-managed: minikube is disabled, and the
  postcreate wrapper carries the SSM secret bootstrap. Nothing regenerates the
  directory, so changes here stay. (Provenance and license attribution:
  `NOTICE`.)
- A credential is rotated in the keychain and pushed, never by a `shell.env`
  edit: [Rotating a credential](docs/environment-files.md#rotating-a-credential).
  After any `shell.env` change, re-run `make push-secrets` so the remote copies
  match.
- Credentials live only in the macOS keychain, git's own credential helper and
  the AWS SSO session, all named by the profile, plus the fragments
  `make push-creds PROFILE=<name>` writes inside the container.
  - Parameter Store (`/devcontainer/<project>/…`) holds the credential-free
    `shell.env` for an EC2 engine; an azure engine's copy publishes to the
    instance's own Key Vault instead, one vault per instance; a gcp engine's
    publishes into its project's Secret Manager under the instance's own
    secrets prefix, five per-instance secrets.
  - None of it is ever in git.

## Layout

- `.devcontainer/`: Devcontainer definition (image + the core features, and a
  file for each bundle in `bundles/`), postcreate setup, shared shell functions
- `.devcontainer/remote-docker/`: Remote engines, EC2 and azure: the transports
  (SSM forward, relay forward), certificate and secret entry points, instance
  config, see its [README](.devcontainer/remote-docker/README.md)
- `remote-instances/`: One remote engine per project: a Terragrunt deployment
  (`terragrunt.hcl`) per EC2 or azure engine (the azure one including
  `root-azure.hcl` and the `_envcommon/remote-azure.hcl` layer), scaffolded by
  `make instance-init`, or an SSH engine declared by an `engine.json` manifest,
  scaffolded by `make engine-init`; see its [README](remote-instances/README.md)
- `provider/azure/`: The azure Terraform module those deployments consume:
  network, platform unit (security group, identity, Key Vault, relay) and VM,
  see its [README](provider/azure/README.md)
- `provider/gcp/`: The gcp Terraform module those deployments consume: network
  (the single IAP-range ingress rule, Cloud Router and NAT), platform unit
  (service account, five Secret Manager secrets) and VM, see its
  [README](provider/gcp/README.md)
- `.devcontainer/nix-family-os/`, `wsl-family-os/`: Host-side proxy (tinyproxy)
  helpers for local mode
- `repos/`: Where project repositories are cloned. Only its `.gitkeep` is
  tracked
- `.agents/skills/`: Canonical agent-agnostic skills home (roster prefixed
  `gd-`); wired into an agent on this Mac by the `skills-*` make targets
- `.claude-plugin/`: The released Claude Code plugin's manifest, whose `skills`
  field names `.agents/skills`; see [Releasing the
  plugin](docs/skills.md#releasing-the-plugin)
- `packages/gd-kit/`: The shared release and repository tooling, a
  standard-library Python package other repositories install by tag; see
  [docs/gd-kit.md](docs/gd-kit.md)
- `config/github-settings.json`: The declared GitHub settings that
  `make github-verify` and `make github-apply` use, listed in
  [docs/gd-kit.md](docs/gd-kit.md#github-settings)
- `.vscode/settings.json`: Workspace git-repo detection (nested clones)
- `docs/devcontainer.md`: Deep dive: the container model, setup flow, the
  unpushed-work guard, Claude Code, secrets, nested repositories, the
  devcontainer file contract
- `docs/environment-setup.md`: Ordered runbook: fresh machine to verified
  container, one verification per step
- `docs/environment-files.md`: Every private configuration value and what it
  does
- `docs/ec2-requirements.md`: Provisioning an EC2 instance by hand: network,
  IAM, host configuration
- `docs/azure-requirements.md`: Provisioning an azure instance by hand: network,
  identity and relay, host configuration
- `docs/gcp-requirements.md`: Provisioning a gcp instance by hand: network,
  security and IAM, host configuration
- `docs/skills.md`: The skill roster: families, flows, coverage guarantee, and
  installing it for an agent
- `docs/gd-kit.md`: The shared package: its modules, including the container
  profile module, the commands it runs as, how this repository and another
  consume it, and the GitHub settings targets
- `docs/profiles.md`: The container profile: the `profile.json` schema, what
  each renderer writes, the desired state and its difference from a container,
  and the targets that write, check and select a profile
- `docs/adr/`: Decision records: the shared package
  ([0001](docs/adr/0001-shared-gd-kit.md)), autonomous merge
  ([0002](docs/adr/0002-autonomous-merge.md)), profiles
  ([0003](docs/adr/0003-profiles.md)) and bundles and the pinned tool ref
  ([0004](docs/adr/0004-bundles-and-tool-ref.md))
- `docs/opencode.md`: The opencode install in the container: providers and
  toggles, the seven shipped MCP servers, the generated agent harness, the
  keep-alive model and the per-user seam
- `CLAUDE.md`: Engineering standards for AI-assisted work in this repo (opencode
  reads the same content as `AGENTS.md`, a symlink to it)
