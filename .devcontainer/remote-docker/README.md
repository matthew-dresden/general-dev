# remote-docker. Remote Docker engines for devcontainers (EC2, azure and gcp)

Laptop-side tooling that connects VS Code Dev Containers to a Docker engine
running on a remote instance: an EC2 instance over an AWS SSM port forward, an
Azure virtual machine over an Azure Relay hybrid connection, or a Google Cloud
virtual machine over a gcloud IAP tunnel, each secured with mTLS.

- Devcontainers run **on the instance**, with source code cloned into named
  Docker volumes there, so containers keep running and lose nothing when the
  laptop disconnects, sleeps, or shuts down.

## Architecture

```mermaid
flowchart LR
  subgraph laptop["laptop"]
    cli["docker CLI / VS Code"]
    ssm["session-manager-plugin"]
  end
  subgraph ec2["EC2 (no inbound ports)"]
    fwd["SSM agent"]
    tls["dockerd TLS listener\n(loopback only)"]
    dockerd["rootless dockerd\n(data on the data volume)"]
    ctr["devcontainer per profile\n(source in named volume)"]
  end

  cli -- "client certificate (mTLS)" --> ssm
  ssm -- "port forward (IAM-authorized session)" --> fwd
  fwd --> tls --> dockerd --> ctr
```

`ps` (the Parameter Store the instance role reads) is not part of this
diagram anymore: an EC2 container reads the `shell.env` its build seeded into
the workspace volume, and the store behind the instance now holds only the
TLS material the certs feature publishes and the instance fetches.

- **No inbound access:** the security group has zero inbound rules. All
  connectivity is outbound SSM.
  - The docker API is authenticated by mutual TLS, and the daemon's TLS listener
    is bound to loopback on the instance, so the port forward is the only way to
    reach it.
  - There is no SSH layer, no key pair and no interactive path to the host at
    all.
  - The azure kind carries the same doctrine in that cloud's vocabulary: its
    network security group's rule list is empty, its VM has no public IP, and
    the transport is an Azure Relay hybrid connection whose listener is a unit
    on the VM dialing *outward* to the relay service; the laptop's forward is
    the sender half, authorized by Entra, and the mTLS docker API rides it to
    the same loopback listener.
  - The gcp kind carries it in that cloud's vocabulary: the VM has no external
    IP, the network's only ingress rule admits Google's IAP range
    (`35.235.240.0/20`) to the daemon's TLS port, and the transport is an IAP
    TCP tunnel the gcloud CLI opens to the VM's internal address; the tunnel
    authenticates with the operator's gcloud identity through IAM, and the mTLS
    docker API rides it to a daemon bound to every interface, rootless, because
    the tunnel terminates on nic0.
- **Survives disconnects:** `shutdownAction: "none"` in devcontainer.json keeps
  containers running when VS Code detaches; `live-restore` keeps them running
  across dockerd restarts; source lives in Docker volumes on the instance.
- **Secrets:** never in git.
  - An EC2 container reads the `shell.env` its build seeds into the workspace
    volume at build time, fresh on every rebuild; an SSH engine (a
    `remote-instances/<name>/engine.json` manifest) does the same, and its
    running container is refreshable with `make push-secrets`. Parameter Store
    is never involved in either.
  - An azure engine's copy publishes to the instance's own Key Vault instead,
    and the container fetches it with the VM's managed identity, with no
    stored credential anywhere on the azure path.
  - A gcp engine's copy publishes into its project's Secret Manager instead, as
    one secret under the instance's prefix beside the TLS material's three and
    their checksum, and the container fetches it with the VM service account's
    metadata token, with no stored credential anywhere on the gcp path.

### Questions this design answers

A short exchange on the decisions the architecture forces; each answer links the
section that goes deeper.

#### Why does `docker context show` name a port on `127.0.0.1`?

- The context's endpoint is `tcp://127.0.0.1:<port>`: the forward's local half.
- The daemon itself is on the instance, bound to its own loopback, and the
  certificate the client presents is what authenticates you; the port number is
  only where the tunnel answers.
- See [Transport](../../docs/devcontainer.md) in the deep dive.

#### What happens when the forward drops?

- Containers keep running (`shutdownAction: "none"`); only your laptop's route
  to the engine is gone.
- An SSM session ends after its idle timeout, so a forward nothing uses does not
  stay open.
- `make connect-status INSTANCE=<name>` names the daemon's state, and
  `make connect-refresh INSTANCE=<name>` reopens it from the recorded command
  without changing the active docker context.
- If the SSO session expired, the refresh says so:
  `aws sso login --profile <profile>`, then refresh again.
- See the "Daily workflow, connect & disconnect" section below.

#### Where do the certificates live, and who reads them?

- Under `~/.docker/certs/<instance>/` on the laptop, one directory per instance:
  the client certificate `make connect-start` presents, the recorded EC2 id, and
  the trust chain.
- `make cert-status` reports client and CA expiry per instance; renewal is
  `make cert-client`, and the server half is `make cert-publish` +
  `make cert-install`.
- See [Certificate lifecycle](../../docs/devcontainer.md).

## Prerequisites (laptop)

- aws CLI v2, authenticated for the sandbox account (`aws sso login`)
- [session-manager-plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
- docker CLI (a local engine is not required)
- git
- azure CLI (`brew install azure-cli`), needed only for azure engines and logged
  in with `az login` before one is provisioned or connected to
- gcloud CLI (`brew install google-cloud-sdk`), needed only for gcp engines and
  logged in with `gcloud auth login` before one is provisioned or connected to
  (the IAP tunnel is gcloud's own process and authenticates with that session)
- Client certificate material for the instance, issued by `make cert-status`'s
  module (`~/.docker/certs/<instance>/`)

`make build PROFILE=<name>` and `make rebuild PROFILE=<name>` additionally
need the devcontainer CLI, git and python3 (which compares timestamps and
generates the override config):

```sh
make devcontainer-cli
```

`make devcontainer-cli` installs the version the Makefile pins, which
[Prerequisites](../../docs/environment-setup.md#prerequisites) describes, with
the Node.js version it needs. `make up PROFILE=<name>` and
`make reopen PROFILE=<name>` also need `jq`, which a build does not
(`brew install jq`). A build that clones origin, which is every build on a
remote engine and every build of a profile that sets `tool_ref`, also needs
`timeout` (`brew install coreutils`, which installs it as `gtimeout`), and a
profile that sets `tool_ref` needs an origin that answers ([A pinned
`tool_ref`](../../docs/devcontainer.md#a-pinned-tool_ref) says which runs and
why).

- Every target checks its own prerequisites and fails with the install command
  for whatever is missing.
- All of the above applies to the remote engine only: on a machine that only
  ever targets a local engine, none of the `REMOTE_*` configuration needs to
  exist, and only the remote targets (`connect-start`, `remote`,
  `push-secrets`) and commands run while the remote context is active validate
  it.

## Scripts

The repo-root `Makefile` is the front door, run `make help` for detailed
documentation of every operation. It contains no logic of its own; each target
delegates to one of these scripts, so there is a single implementation per
operation and both entry points stay in step.

- `devcontainer_config.transport`: Installs an instance's TLS material
  (`make cert-install`). Forward establishment is not here:
  `devcontainer_config.forwards` owns it (`make connect-start`, a background
  daemon that returns once docker answers), and `make up PROFILE=<name>`
  reopens a dead forward through the same idempotent opener.
- `push-secrets.sh`: Transform local `shell.env` for remote use (the shared
  rules in `config-payload.sh`) and publish it to a store kind's store. Against
  an SSH engine (`engine.json`) there is no store: the same transform seeds the
  workspace volume at build time, and this script refreshes `shell.env` in the
  running container instead. An EC2 engine is refused: its container is seeded
  at build time, so there is nothing to publish and nothing to refresh.
- `config-payload.sh`: The remote transform of `shell.env`, rendered once and
  consumed by every channel: the build-time volume seed (local, SSH and EC2
  engines) and the two store publishes (azure, gcp).
- `container.sh`: Container lifecycle for a profile: build, status,
  start/stop/restart, unpushed-work check, teardown, rebuild report, the profile
  push and its verification, and seeding the VS Code server (`vscode-server`,
  which `reopen` runs for you).
- `lib.sh`: Shared functions (sourced by the others), including the failure
  translation described below.
- `../resmon-disks.py`: Runs from `postAttachCommand`, by the absolute path
  postCreate links it to (`~/.local/bin/`), because an attached container gives
  the hook no workspace to run in. Points the Resource Monitor extension at the
  devices behind `/workspaces` and `/tmp`, resolved per host.
- `config.env`: Defaults (daemon user, context names, VS Code server download
  endpoint and channel, the host proxy, the container shell, the tool cache).
  Every value is overridable via environment variables, including
  `SKIP_VSCODE_SERVER_SEED=1` to open a window without seeding the server. It
  holds no default for the instance ID, the region or the profile. The ID is the
  one `make instance-link` and `make instance-deploy` record in
  `~/.docker/certs/<name>/instance-id`. `REMOTE_AWS_REGION` and
  `REMOTE_AWS_PROFILE` come from the environment or from `shell.env` for the
  scripts of this folder (`make up PROFILE=<name>`, `make push-secrets`, the
  `cert-*` targets), for `make connect-start` (and so `make remote`) and for
  `make instance-deploy`.
  The targets that only run Terragrunt or a power operation (`instance-plan`,
  `instance-destroy`, `instance-stop`, `instance-start`, `bucket-list`,
  `bucket-delete`) read the exported `REMOTE_AWS_REGION` alone, because
  `remote-instances/root.hcl` reads it from the process environment. A target
  that finds a required value missing stops and names it.

## Launching a container on the remote engine

A profile runs on a remote instance when its `engine` field is
`{"instance": "<name>"}` ([profiles.md](../../docs/profiles.md)). The profile is
created, checked and saved as steps 6 to 10 of
[environment-setup.md](../../docs/environment-setup.md) say.

1. Push this repository's branch to GitHub: a remote engine clones origin. (A
   profile that pins a `tool_ref` needs that ref on origin instead.)
2. On an azure or gcp instance, `make push-secrets INSTANCE=<name>`, once per
   instance (re-run after token rotation or template changes). An EC2 or SSH
   engine needs no push: the build seeds `shell.env` into the workspace volume.
   The project is `general-dev`, pinned: its name is not taken from the folder
   of the checkout or from `PROJECT_NAME`.
3. `make up PROFILE=<name>`, which opens the instance's forward, builds the
   container (cloning origin into a volume on the engine; the build seeds
   `shell.env` into it, and the azure and gcp wrappers fetch their store copy
   when the seeded file is absent), pushes the profile and
   opens VS Code attached to the container. The same steps by hand are
   `make connect-start INSTANCE=<name>`, `make build PROFILE=<name>` and
   `make reopen PROFILE=<name>`.
4. Reconnect later (any laptop state): run `make up PROFILE=<name>`. The
   container was running the whole time.

Containers of several profiles run concurrently: each profile creates its own
volumes and container on the shared engine.

### Naming instances

A container built by `make build PROFILE=<name>` is named
`general-dev-<name>` (`runArgs` in the override the build generates, which
replaces the name in `devcontainer.json`) instead of taking Docker's random
names.

- The name carries the profile, so containers of different profiles coexist on
  one engine and are easy to tell apart in the **Attach to Running Container**
  list.

Every container of the project carries the label
`devcontainer.project=general-dev`, and the profile that built it
`devcontainer.profile=<name>`, so targets that act on a single container select
it by its profile:

- `make status` lists every container with its profile; `PROFILE=<name>`
  selects one:

```bash
make stop PROFILE=review
make clean PROFILE=review
```

## Daily workflow, connect & disconnect

- One-time setup of this machine (host tools, the SSO profile, and the
  certificate authority and client certificate this transport presents) is what
  the `gd-env-setup-local` and `gd-env-setup-remote` skills do.
- They ask what they need, state any command they cannot run themselves, and
  verify the result rather than assuming it.

- The `make` targets run from the repository root and cover the whole lifecycle;
  `make help` documents them.
- There are no shell aliases: the Makefile already gives every capability an
  alias would wrap, and aliases are one more thing to keep in step with it.

- Every profile names its own engine, so one terminal can drive a profile on
  this machine's engine while another drives one on an instance, with no
  context switching; see
  [docs/environment-setup.md](../../docs/environment-setup.md)'s "Working with
  several engines at once", and `make list-instances` for what exists.

**Connect (or reconnect after sleep/reboot/SSO expiry):**

1. `make up PROFILE=<name>`, which opens the forward again if it dropped. If it
   fails with an auth error, run `aws sso login --profile <profile>` first.
2. Or open the forward with `make connect-start INSTANCE=<name>` and then open
   the window with `make reopen PROFILE=<name>`. Your container was running the
   whole time; terminals and processes inside it are exactly where you left them
   (a Claude session that lost its terminal resumes with `ccdr`).

> Always reconnect with `make reopen PROFILE=<name>` or
> `make up PROFILE=<name>`. They attach to the container by its name on its
> engine, so the window needs no bootstrap helper and no local folder.

**Disconnect, there is nothing to shut down:**

- Just close the VS Code window (or sleep/shut the Mac). Containers on EC2 keep
  running (`shutdownAction: "none"`), including any long-lived agent sessions
  inside them.
- `make disconnect` is only needed when you want NEW VS Code / docker operations
  to target the local engine again. It stops nothing remotely, and
  already-open remote windows are unaffected.

### Git credentials when nothing is attached

While VS Code is attached, the Dev Containers extension forwards the laptop's
git credentials into the container, so git "just works".

- Detach, which is the point of the tmux session above, and that forwarding is
  gone.
- An unattended agent can commit but cannot push unless the container holds
  credentials of its own.

So the container gets a credential of its own:

```bash
make push-creds PROFILE=<name>
```

- A build runs this as its final step, so a freshly built container already has
  one.
- Run it again whenever the credential on your machine changes or is revoked.

It copies credentials that already work **on this machine**, asked for via
`git credential fill`, so it uses your configured helper (Git Credential Manager
or osxkeychain on macOS, libsecret / gh / store on Linux) with no separate token
to maintain. It asks for one for the profile's default account and one for each
account the profile routes an organization to, so a work account that alone can
read the work organizations comes along.

- The secrets travel on stdin, so they appear in neither the exec's arguments
  nor its inspect output, and land in `~/.git-credentials` mode 600, with the
  username rules in `~/.config/git/config`.
- The command then proves it works with `git ls-remote origin` and a detached
  check of every stored account, and fails if either is rejected.
- Why those files, and how this coexists with VS Code's own forwarding: the Git
  credentials section of [docs/devcontainer.md](../../docs/devcontainer.md).

> The credential is stored in a file on the shared engine. Anyone with docker
> access to that instance can read it.

postCreate writes no credential. It only sets `credential.helper store` and the
SSH→HTTPS URL rewrite; `GIT_AUTH_METHOD`, `GIT_TOKEN` and the ssh-key path in
`shell.env` are never consulted.

To check a container's credentials directly, with no VS Code window attached:

```bash
docker exec -u vscode <container> bash -lc \
  'cd /workspaces/general-dev && GIT_TERMINAL_PROMPT=0 git ls-remote origin'
```

- `could not read Username` means it has none, run
  `make push-creds PROFILE=<name>`.
- Local commands like `git status` and `make check PROFILE=<name>` keep working
  regardless, so this failure stays hidden until something tries to push.

### Keeping work running across a disconnect

VS Code **terminates terminal processes when the window closes**.

- Terminal persistence (`persistentSessionReviveProcess`) restores the tab and
  its scrollback and starts a fresh shell; a command that was mid-run does not
  resume.
- No VS Code setting changes that.

So every terminal opens inside a shared tmux session named `main`
(`terminal.integrated.profiles.linux` in `devcontainer.json`).

- The tmux server is a daemon VS Code does not own, so anything running in it, a
  Claude session, a long build, survives the window closing.
- Reattach to the container, open a terminal, and you are back in the same
  session with the work still going.
- Nothing to remember on the way out; `-A` attaches to the existing session or
  creates it.

Inside the container, `tm-help` lists every command and key binding. Type `tm`
and press Tab to discover them; each also takes `--help` for detail. They are
defined in `.devcontainer/tmux-commands.sh`, sourced into bash and zsh by
postcreate.

- `tm-session-open [name]`: Go to a session, creating it if missing (default:
  `main`)
- `tm-session-pick`: List sessions and open the one you name
- `tm-session-new <name>`: Create a session and go to it; refuses an existing
  name
- `tm-session-list`: List sessions
- `tm-session-current`: Name of the session you are in
- `tm-session-rename <name>`: Rename the session you are in
- `tm-window-new [name]`: New window in this session
- `tm-window-list`: List windows in the current session
- `tm-window-rename <name>`: Rename the current window
- `tm-session-detach`: Leave the session; everything keeps running
- `tm-session-kill <name>`: Kill one named session
- `tm-session-kill-all`: Kill every session
- `tm-help`: All commands and key bindings

- Every window and pane runs zsh.
- tmux opens `default-shell`, which is the account's login shell and is bash
  here, so the terminal profile's `zsh` argument only applied when it *created*
  the session: attaching to an existing one, or opening a window with
  `Ctrl+b c`, landed in bash.
- `tmux.conf` sets `default-shell`, and postcreate rewrites that line with the
  zsh it resolved, since a committed config cannot know where zsh was installed.

A session holds windows, a window holds panes. A window is a whole screen, like
a tab, and only one is visible at a time; panes are splits inside the window you
are looking at, and are all visible together.

- `Ctrl+b w`: Pick a window from a list
- `Ctrl+b c` / `Ctrl+b ,`: New window / rename it
- `Ctrl+b n` / `Ctrl+b p` / `Ctrl+b <number>`: Switch windows
- `Ctrl+b %` / `Ctrl+b "`: Split the window into panes, left|right / top-bottom
- `Ctrl+b o` / `Ctrl+b x`: Cycle between panes / close one
- `Ctrl+b [`: Scroll back (`q` exits)
- Plain non-persistent shell: pick the `zsh` profile from the terminal dropdown

- The terminal dropdown offers three profiles.
- `tmux` is the default and always opens the shared `main` session.
- `tmux: pick session` runs `tm-session-pick`, which lists the sessions that
  exist and opens the one you name, creating it if the name is new.
- `zsh` is a plain shell outside tmux.
- A VS Code profile is fixed configuration and cannot list sessions that did not
  exist when the container was built, which is why the choice is made by
  `tm-session-pick` rather than by more profiles.

The `b` is lowercase and takes no Shift: hold Ctrl, tap `b`, release both, then
press the second key on its own. Shift appears only when the character itself
needs it, as in `%` and `"`.

- `.devcontainer/tmux.conf`, installed to `~/.tmux.conf` by postcreate, turns
  the mouse on: the wheel scrolls the pane's own history, clicking focuses a
  pane, and dragging a border resizes one.
- Without it tmux ignores the wheel and the terminal falls back to sending arrow
  keys, which walks shell history and prints `^[[A`.
- It also raises tmux's scrollback from its 2000-line default to the 100000 that
  `devcontainer.json` asks VS Code for, since tmux keeps its own and would
  otherwise discard everything past 2000.
- Mouse selection becomes tmux's rather than the terminal's, so hold Shift while
  dragging to select for the system clipboard.

Because every VS Code terminal attaches to the *same* session, opening a second
terminal tab mirrors the first. Use tmux windows rather than VS Code tabs to run
several things side by side.

What this does and does not survive:

- Closing the VS Code window, quitting VS Code, laptop sleep or shutdown: yes
- Losing the SSM tunnel or SSO session: yes
- `make stop PROFILE=<name>` / `make restart PROFILE=<name>` / container
  recreate: **no**, the tmux server dies with the container

tmux is installed via `EXTRA_APT_PACKAGES` in `shell.env`, which every build
seeds into the workspace volume (on azure and gcp also published beside the
store copy), and which postCreate installs from. A container built before that
variable was set will not have it: rebuild it.

## Stopping and rebuilding a project container

Pick the smallest operation that does what you need; a full teardown throws away
the checkout in the volume.

- Pause work, free the CPU
  - Do this: `make stop PROFILE=<name>` / `make start PROFILE=<name>`
  - Checkout in the volume: preserved
- Container wedged, image is fine
  - Do this: `make restart PROFILE=<name>`
  - Checkout in the volume: preserved
- Start completely fresh
  - Do this: `make rebuild PROFILE=<name>`
  - Checkout in the volume: **destroyed**

### First: the volume is the only copy of your work

The workspace volume holds a working tree independent of your Mac.

- What you change there is on neither the Mac nor GitHub until you push it *from
  inside the container*, and a rebuild clones again (from `origin` on a remote
  engine, from the Mac checkout on the local one, and from `origin` at the ref
  on every engine for a profile that pins a `tool_ref`), so anything unpushed
  there does not come back.
- The local clone carries the commits reachable from the checked-out branch of
  the Mac checkout, unless the profile pins a `tool_ref`. A branch that is only
  on the Mac is not in the container, so the guard does not flag it.

```bash
make check PROFILE=<name>   # exits non-zero if the workspace holds
                            # uncommitted changes, a branch with no upstream,
                            # a commit no remote has, a stash, or a tag no
                            # remote ref contains
```

- It runs on every engine, local and remote, and walks every repository under
  the workspace, `repos/*`, worktrees and submodules included, naming the path
  of each one it reports and never printing file contents
  ([Guarding unpushed work](../../docs/devcontainer.md#guarding-unpushed-work)).
- `make clean PROFILE=<name>` and `make rebuild PROFILE=<name>` run this first
  on a container that exists, and refuse to destroy a workspace that holds work
  nothing else has or that could not be inspected. `ALLOW_UNPUSHED=1` on either
  overrides that deliberately, and [what each override
  skips](../../docs/devcontainer.md#what-each-override-skips) is stated once, in
  the devcontainer internals, with what they do when [no container
  exists](../../docs/devcontainer.md#a-volume-with-no-container).
- The underlying query for the main checkout alone, if you want to run it by
  hand:

```bash
docker exec -u vscode <container> git -C /workspaces/general-dev status --short
```

`-u vscode` is required; as root, git aborts with "detected dubious ownership".

If that prints anything you want to keep, push it before tearing down:

```bash
docker exec -u vscode <container> git -C /workspaces/general-dev add -A
docker exec -u vscode <container> git -C /workspaces/general-dev commit -m "wip"
docker exec -u vscode <container> git -C /workspaces/general-dev push
```

### Identify what the project owns

Each profile owns one container, the image it runs, and five volumes:

- container: `general-dev-<profile>`, carrying the labels
  `devcontainer.project=general-dev`, `devcontainer.profile=<profile>` and
  `devcontainer.profile.ref`
- image: `general-dev-<profile>:<the profile's ref as a tag>`, which a clean keeps
  while another container still uses it ([how the image is
  named](../../docs/devcontainer.md#one-container-for-each-profile))
- workspace volume: `general-dev-<profile>`
- Claude state volume: `general-dev-<profile>-claude`, labeled
  `devcontainer.persist=claude`
- VS Code server volume: `vscode-server-general-dev-<profile>`, labeled
  `devcontainer.persist=vscode-server`
- VS Code extension cache volume: `vscode-extensions-cache-general-dev-<profile>`,
  labeled `devcontainer.persist=vscode-extensions-cache`
- docker-in-docker volume: `dind-var-lib-docker-<devcontainerId>`

```bash
docker ps -a --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
docker inspect <container> --format '{{index .Config.Labels "devcontainer.profile"}}'
docker inspect <container> --format '{{json .Mounts}}'
```

### Full teardown

```bash
make clean PROFILE=<name>
```

It reads the container's own mounts before removing it, so the volumes it
deletes are the ones actually attached, not guessed from a naming convention,
and it asks the engine for the image the container records at the same time.
It then removes the container, those volumes, and the image unless another
container still uses it or the engine does not hold it, whether the container
records a name, an id or a digest, which the closing line says. An engine that
does not answer ends the run before anything is removed, and any other refusal
to remove the image ends it with docker's reason.

- The Claude state volume is one of those volumes, and the report lists it with
  its `devcontainer.persist` label
  ([what a rebuild and a clean do with it](../../docs/devcontainer.md#one-container-for-each-profile)).
- A profile whose container is gone but whose volumes are left is cleaned up
  too, as [a volume with no
  container](../../docs/devcontainer.md#a-volume-with-no-container) says.

- `minikube-config` and `vscode` (the Dev Containers extension's engine-wide
  server cache) are excluded as shared (`SHARED_VOLUMES` overrides the list).
- A volume under the VS Code server directory that carries no
  `devcontainer.persist` label is the shared pair containers built before
  per-profile volumes mounted, and the teardown keeps it, since a container of
  another profile may still mount it.
- The base image `CLONE_IMAGE` names (`base:ubuntu` by default) and
  `vsc-volume-bootstrap` stay cached: they hold no project state and make the
  rebuild faster.

The equivalent by hand:

```bash
docker rm -f <container>
docker volume rm general-dev-<profile> general-dev-<profile>-claude \
  vscode-server-general-dev-<profile> \
  vscode-extensions-cache-general-dev-<profile> \
  dind-var-lib-docker-<devcontainerId>
docker rmi <image>
docker ps -a && docker volume ls && docker images    # confirm the engine is clean
```

### What a checkout from before profiles left

`list-leftovers` is the read-only half: on the engine it addresses it lists
every container carrying the project label with no profile label, every
container whose project label names another project, and every workspace
volume named for a branch that no container mounts and no profile's name
selects. Beside each one it names the command that removes it, and a
profile's container is in no line. The profile names come from
`GD_PROFILES_DIR` through `devcontainer_config.cli profile-names`, so a
refusal there is the selection's own message, before anything is listed.

`clean-leftovers` is the gated half. It refuses without `CONFIRM=destroy`
(the target acts on whatever it finds, so unlike the clean of one named
profile it is never unconfirmed), and a branch-keyed volume nothing mounts is
refused without `ALLOW_UNPUSHED=1`, because the unpushed-work guard runs
inside a container and has nowhere to run for it. Each container then goes
through the same guarded teardown a profile's container goes through above,
and each leftover volume is removed by name. A container of another project
name is logged as left as it is, and no command of this run addresses it.

### Build and rebuild

```bash
make build PROFILE=<name>      # create the container
make rebuild PROFILE=<name>    # clean, then build
```

- Both block until the container is actually up, through the image build *and*
  postCreate, and exit non-zero if either fails, so they are safe to script.
- `rebuild` checks everything the build needs before destroying anything: the
  tools, `shell.env`, the configuration, the profile, the credential for origin
  and [the label of the Claude state
  volume](../../docs/devcontainer.md#a-volume-with-no-container), so a check
  that fails cannot leave you with neither a container nor a way to create one.
- `rebuild` says which volumes it removed and which it kept.

What `build` does:

1. Generates an override config, the resolved `devcontainer.json` with
   `workspaceMount` pointed at the workspace volume, the profile's names,
   labels, the engine kind's environment, and `build.dockerfile` and
   `build.context` rewritten absolute, since the override lives in a temp file
   and the CLI resolves relative paths against it. The committed file is
   untouched.
2. Creates the volume `general-dev-<profile>-claude` if it is not there, and
   hands it to the container's user.
3. Clones the repo into a volume named `general-dev-<profile>` on the engine,
   using the cached base image, then hands the tree to the container's uid. A
   remote engine clones **origin**; the local engine clones this checkout, and
   the commits reachable from its checked-out branch are in the container,
   pushed or not. A profile that pins a `tool_ref` clones origin at that ref on
   every engine ([A pinned
   `tool_ref`](../../docs/devcontainer.md#a-pinned-tool_ref)). A build that ends
   before a container exists removes the
   volume it made; [Creating the
   container](../../docs/devcontainer.md#creating-the-container) says what else
   it does.
4. Runs `devcontainer up` against it.
5. Pushes the profile into the container, the same push as
   `make push-creds PROFILE=<name>`, and ends with the push's closing line,
   `the profile is in the container` unless an entry waits for a rebuild
   ([Entries that need a
   rebuild](../../docs/profiles.md#entries-that-need-a-rebuild)). A credential
   that cannot be resolved fails this step and the build exits non-zero, with
   the container up and the profile not in it.

It refuses to start, before anything is made or removed, when:

- Branch missing from `origin`, or has unpushed commits (a remote engine only,
  and not for a profile that pins a `tool_ref`)
  - Why: the checkout is cloned from origin
  - Override: `ALLOW_UNPUSHED=1`
- `.devcontainer` has uncommitted changes (every engine, and not for a profile
  that pins a `tool_ref`, which reads the folder of the ref)
  - Why: config is read from your machine while the checkout comes from
    commits, so the container would not contain the config that built it
  - Override: `ALLOW_UNSAVED=1`, or commit the change; a path marked `??` that
    no current release makes is deleted
- `shell.env` is not readable (the local, SSH and EC2 engines)
  - Why: the build seeds it into the workspace volume
  - Fix: `make init`
- This checkout has no `origin` remote, or this machine holds no git credential
  for it, or its credential helper does not answer within
  `CREDENTIAL_HELPER_TIMEOUT` (a remote engine, and a profile that pins a
  `tool_ref` on any engine)
  - Why: the engine clones origin and cannot prompt
  - Fix for a helper that does not answer: store a credential for the host
    (`gh auth login`), or allow it longer; [Creating the
    container](../../docs/devcontainer.md#creating-the-container) says how
- The profile's folder has uncommitted changes or unpushed commits
  - Why: the container records the ref of its profile
  - Override: `ALLOW_UNSAVED=1`
- A container for this profile already exists on the engine
  - Fix: `make rebuild PROFILE=<name>` replaces it, `make up PROFILE=<name>`
    uses it
- A workspace volume of this profile is left with no container
  - Fix: [a volume with no
    container](../../docs/devcontainer.md#a-volume-with-no-container) says what
    removes it

A build on an azure or gcp engine also publishes `shell.env` when this
machine's copy is newer than the one in the engine's store, since postCreate
bootstraps it from there and the container would otherwise come up with stale
configuration. It publishes and does not refuse, and it removes nothing from the
store: it passes `SECRETS_PUBLISH_ONLY=1` to `push-secrets.sh`, so the removal that
`make push-secrets` and `make instance-deploy` run ([the profile map that earlier
releases published](../../docs/environment-setup.md#upgrading-from-before-profiles))
cannot fail a build. `SKIP_SECRETS_CHECK=1` leaves the store alone. An EC2 or SSH
build has no store copy to compare against: its seed is fresh on every rebuild.

- A build blocks, reports an exit code and can be scripted. Every container of
  this project is built from a profile; the containers VS Code's own
  clone-in-volume and Reopen in Container commands create are ones no target
  selects by profile.
- Reconnect on later sessions with `make reopen PROFILE=<name>`.

## Instance reference (sandbox `<aws-account-id>`, us-east-1)

- Instance: `<ec2-instance-id>` (c8g.4xlarge, Ubuntu 24.04 arm64)
- VPC / subnet: `<vpc-id>` / `<subnet-id>` (public, dedicated)
- Security group: `<security-group-id>` (no inbound)
- IAM role: `general-dev-remote-docker` (SSM core + read `/devcontainer/*`
  params)
- Storage: 100GB gp3 root + 1TB gp3 (6000 IOPS / 500 MB/s) ext4 `-i 8192` at
  `/var/lib/docker`
- Protections: API termination + stop protection enabled; IMDSv2 required, hop
  limit 2

To stop the instance (cost saving), first disable stop protection: `aws ec2
modify-instance-attribute --instance-id <ec2-instance-id> --no-disable-api-stop
--region us-east-1`

## When something fails

Failures from `docker`, `aws` and the `devcontainer` CLI are translated before
they reach you.

- Each one names the cause and the command that fixes it, so a message like
  `conflict: unable to delete ... (must be forced)` arrives as an explanation of
  which other container still holds the image and what to do about it.
- The wrappers are `rd_docker`, `rd_aws` and `rd_devcontainer_up` in `lib.sh`.
- Anything with no translation yet still prints the tool's own message, labeled
  as untranslated, rather than a bare exit code.

Two rules keep it honest, and both matter when editing these scripts:

- Only calls where a non-zero status is an *error* go through the wrappers.
  Where it is an *answer*, such as "does this volume exist" or "does the
  workspace hold work that exists nowhere else", the command is called directly
  and the caller reads the status. `rdc_exec_probe` in `container.sh` is that
  distinction made explicit.
- On the bash 3.2 that macOS ships, `set -e` does not apply inside a command
  substitution. A helper that fails there ends only its own subshell, and its
  caller carries on with an empty value and reports something else. Anything
  capturing the output of a function that can fail therefore writes
  `x="$(f)" || exit $?` rather than relying on `set -e`.

`devcontainer up` is never captured into a variable, and its two streams are
relayed together or not at all.

- It renders a live log for minutes at a time, so `rd_devcontainer_up` sends
  each stream through a `tee` that writes what it reads to where the stream was
  going and keeps a copy. Nothing waits for the build to end, and neither what
  each stream holds nor the CLI's exit status is changed. Each stream keeps its
  order and the order between the two streams is not kept, so the CLI's summary
  is one of the lines of the log and not always the last.
- The relay is made of `tee`, `mkfifo`, `mktemp` and `awk`. `rdc_build_prereqs`
  asks for them with the other tools a build needs, before a rebuild removes
  anything, and `rd_devcontainer_up` asks again before it starts the CLI.
- The copies are read once the CLI has exited, for the Python feature's warning
  that it installed an interpreter without verifying it. A build whose log holds
  that line is refused
  ([the refusal](../../docs/devcontainer.md#a-build-refuses-an-interpreter-the-feature-did-not-verify)
  says what the person does). What it says depends on whether the profile sets
  a `tool_ref`, which reaches the script as `TOOL_REF`, empty when it sets
  none, so `rd_devcontainer_up` refuses a build that was not given `TOOL_REF`
  before it starts the CLI.
- Relay both streams or neither. Capturing only stdout to parse its JSON summary
  made the log arrive without carriage returns, so every line started where the
  previous one ended. The CLI chooses between a terminal build and a plain one
  by whether its stdout is a terminal (read from the source of the pinned
  release, not measured here), so with both relayed it takes the plain path it
  takes in CI.
- A script that runs `rd_devcontainer_up` removes `RD_UP_SCRATCH`, the folder
  the relays keep their files in, in its exit trap.

## Troubleshooting

- **`bind source path does not exist: /Users/<you>/…` when starting a
  devcontainer:** you used **Reopen in Container** on a local folder while the
  remote context was active.
  - The daemon resolves a path a container mounts from this Mac, so the engine
    looked for your Mac path and did not find it.
  - There is nothing to fix in `.devcontainer/`: a container of this project is
    built from a profile into a volume, and opened with
    `make reopen PROFILE=<name>`.
  - The local folder and the workspace volume are separate checkouts that can
    hold different uncommitted changes. Check the volume before assuming work is
    lost: `make check PROFILE=<name>`.
- **`docker version` hangs / SSH fails:** AWS SSO session expired, run
  `aws sso login --profile <profile>`. Then re-run
  `make connect-refresh INSTANCE=<name>`.
- **An EC2 forward ended with "session timed out due to inactivity", and
  `make verify-container PROFILE=<name>` reports the engine unreachable:** run
  `make connect-refresh INSTANCE=<name>`. The cause is in the entry "A remote
  target reports the engine unreachable" of the
  [Troubleshooting](../../docs/environment-setup.md#troubleshooting) section of
  the runbook.
- **An azure connect fails with 401:** the sender's Entra token expired (it
  lives roughly an hour). Run `az login`, then
  `make connect-refresh INSTANCE=<name>`.
- **The azure relay answers 404, no listener:** the VM-side listener stops
  itself when idle, because azure bills listener-hours while a connected
  listener exists. `make connect-refresh INSTANCE=<name>` re-runs the recorded
  command, which starts the listener first (through one `az vm run-command
  invoke`); run that rather than retrying the call that surfaced the 404.
  `make connect-start INSTANCE=<name>` does the same only when no forward is
  open, and leaves one that is already open alone.
- **The azure listener refuses to start:** read why with the same channel the
  start used: `az vm run-command invoke -g <resource-group> --vm-name <vm-name>
  --command-id RunShellScript --scripts "journalctl -u gd-relay -n 50
  --no-pager"`, then take the action its output names.
- **Every azure probe dashes / the VM is deallocated:**
  `make instance-start INSTANCE=<name>` starts the VM and waits until its agent
  reports ready, then `make connect-refresh INSTANCE=<name>` re-opens the
  forward.
- **A gcp connect fails with an authorization error and the daemon gone:** the
  tunnel child authenticates with the ambient gcloud session, which expired. Run
  `gcloud auth login`, then `make connect-refresh INSTANCE=<name>`.
- **Every gcp probe dashes / the VM is TERMINATED:**
  `make instance-start INSTANCE=<name>` starts the VM and waits for the startup
  script's `general-dev/provisioned` marker, then
  `make connect-refresh INSTANCE=<name>` re-opens the tunnel.
- **A gcp cert-install or instance-start times out naming `general-dev/error`:**
  the VM's startup script recorded its own diagnostic; resolve the failing step
  it names in the project (a missing secret, a denied binding), then re-run. The
  serial console carries the same log:
  `gcloud compute instances get-serial-port-output <vm> --zone <zone>`.
- **Instance not Online in SSM:** check instance state and
  `aws ssm describe-instance-information` in us-east-1.
- **postCreate fails with "shell.env not found … the store bootstrap failed":**
  on an azure or gcp instance `make push-secrets INSTANCE=<name>` wasn't run for
  it, or its record is missing the store addressing the wrapper reads; on an
  EC2 instance the build seeds `shell.env` into the volume, so the container
  carries no store addressing at all and the remedy is the rebuild the failure
  names.
- **Back to local development:** `make disconnect`, switches to the local
  engine's context: `LOCAL_DOCKER_CONTEXT` from `config.env` when it is set,
  otherwise the context `docker context show` names active.
  - The `default` context points at Docker Desktop's socket, which is not what
    runs on this laptop.
  - Nothing about the remote engine depends on the local one; the local context
    only matters when you want to build or run containers on the Mac itself.
