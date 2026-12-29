# Devcontainer internals

How this workspace's container is defined, provisioned, and supplied with
secrets, in both local and remote mode.

- A container is made for one profile. [profiles.md](profiles.md) holds what a
  profile declares and how a target selects one, and
  [environment-setup.md](environment-setup.md) is the ordered setup from a fresh
  machine to a running container.
- Remote-engine operations (tunnel, EC2 reference, troubleshooting) live in
  [`.devcontainer/remote-docker/README.md`](../.devcontainer/remote-docker/README.md).

## One container for each profile

Every target that acts on a container acts on the one the `PROFILE` variable
names, and the profile names the engine it runs on, so the same command reaches
a container on this machine's engine or on a remote instance's.

- The container, its workspace volume, its Claude state volume and its two VS Code
  volumes are named for the profile: `general-dev-<name>` (the container and the
  workspace volume), `general-dev-<name>-claude`,
  `vscode-server-general-dev-<name>` and
  `vscode-extensions-cache-general-dev-<name>`. The project name `general-dev` is
  pinned, so every machine names them the same.
- The image a build makes is named for the profile and the ref of its folder:
  `general-dev-<name>:<ref as a tag>`, the ref with each `/` folded to a `.` because
  a docker tag holds no slash. The build passes the name to the CLI in the override
  configuration it builds from, so no folder enters the name: two clones of one
  commit in differently named folders build the same tag, and two profiles never
  share one, so a clean of one profile never removes the tag another container was
  built from. The label `devcontainer.profile.ref` on the container stays where the
  ref is read from, slashes included, and the tag agrees with it. `make status` and
  `make clean PROFILE=<name>` show the ref beside the image.
- Containers of different profiles run side by side on one engine, each with
  volumes of its own and each attached to by a VS Code window of its own.
  `make status` and `make list-containers` list every profile's container, and
  `make profile-list` adds the profiles that have none, naming the volumes of
  each beside its state.
- A container built before profiles carries no profile label, and a workspace
  volume named for a branch is selected by nothing, so neither is a target's
  selection: `make list-leftovers` lists both, each with the command that
  removes it, and `make clean-leftovers CONFIRM=destroy` removes the ones of
  this project behind the guard and the confirmation
  ([Upgrading from before profiles](environment-setup.md#upgrading-from-before-profiles)).
- The workspace volume holds a clone of this checkout, or of origin at the ref
  of a profile that pins a `tool_ref` ([A pinned `tool_ref`](#a-pinned-tool_ref)),
  and is the only copy of whatever in it is not pushed, so the targets that
  destroy it run [the guard](#guarding-unpushed-work) first, on every engine.
- The Claude state volume holds Claude Code's login and history and outlives
  the container: a rebuild keeps it and `make clean PROFILE=<name>` removes it
  ([Claude Code](#claude-code)). The label `devcontainer.persist=claude` marks
  it as state that outlives the container, and a rebuild keeps every volume
  that carries a `devcontainer.persist` label.
- `make reopen PROFILE=<name>` opens the container's window by the container's
  name and its engine, never from a local folder.
- A rebuild and a clean act on one profile, so the container of another profile
  is untouched. `status`, `start`, `stop`, `restart`, `check` and `clean` also
  take `ALL=1` in place of `PROFILE`, which acts on every container of this
  project on every engine, one engine after the other, and `clean` then needs
  `CONFIRM=destroy`. `list-leftovers` and `clean-leftovers` name no profile at
  all: the first reports what no profile target selects, the second removes it
  behind the guard and the confirmation, and `ALL=1` takes both across every
  engine.

## Definition

`.devcontainer/devcontainer.json`:

- Built from `.devcontainer/Dockerfile`, user `vscode`, workspace at
  `/workspaces/general-dev`, the same path in every container.
  - The Dockerfile declares a `# syntax=docker/dockerfile:1` directive (required
    for the heredoc `RUN` form used below) and is
    `FROM mcr.microsoft.com/devcontainers/base:ubuntu` plus three layers, the
    latest Ubuntu LTS ([Versions](#versions)).
  - The first layer creates `~/.vscode-server` and the directories the server
    volumes mount over, owned by `vscode`.
  - Why ownership matters: Docker creates a missing mount point as a named
    volume that is empty and root-owned, and VS Code installs its server as
    `vscode` before any lifecycle hook has run, so nothing inside the container
    can hand those directories over in time.
  - Without it the failure is fatal: the extension runs
    `devcontainer up --skip-post-create`, then installs the server itself and
    stops at `ln: failed to create symbolic link
    '/home/vscode/.vscode-server/bin/<build>': Permission denied`.
  - Ownership set in the image is what a fresh volume is initialized with, so
    the mount points are writable from the moment the container starts.
  - A build avoids it, because it runs the whole of `devcontainer up`,
    postCreate included, before it seeds the server.
  - The second layer installs the AWS session-manager-plugin (see the dedicated
    bullet below).
  - The third layer installs the Google Cloud SDK, `gcloud`, from Google's own
    apt repository, after checking the pinned fingerprint of its signing key; a
    mismatch fails the build.
  - The second and third layers install the tools of the `aws` and the `gcp`
    bundle, which no feature installs, so each runs only for its bundle. The
    Dockerfile declares `ARG GD_BUNDLES=""`, the empty default meaning a
    `devcontainer up` with no override installs neither the Session Manager
    plugin nor `gcloud`, and the override passes the bundles of the profile as
    `build.args.GD_BUNDLES`, comma separated. Each layer begins, right after
    `set -euo pipefail`, with a one-line gate that exits successfully unless
    that list names its bundle as a whole word, so `aws` does not select a
    layer for `awsx`. The signature and fingerprint checks that follow the gate
    are unchanged.
  - `devcontainer_config.dockerfile_steps` reads the Dockerfile on every build
    of a config folder that has bundles. It refuses a layer that uses the
    argument in any other way, a layer that names a word that is not a bundle,
    an argument that is not declared once with that default before the first
    layer it gates, and a Dockerfile with no layer for a bundle of the profile
    that claims one. The refusal names the Dockerfile and comes before anything
    is made, because a layer that always runs, or never does, says nothing.
- Features: the file holds the core, the features every container has: Python,
  Node LTS with pnpm and yarn, common-utils, github-cli, docker-in-docker,
  claude-code, uv and apt-packages (`jq` is in its list), each at its latest
  release, except that Python is the newest line its feature can verify
  ([Versions](#versions)). The core's Python feature installs no tool
  of its own: its `installTools` is `"false"` and it has no `toolsToInstall`.
  The bundles are the optional groups of tools a profile adds on top of the
  core. A bundle owns its tools and the VS Code extensions and settings that
  exist only because of them, and each is a file of its own,
  `.devcontainer/bundles/<name>.json`, that holds up to three keys and no other:
  - `features` are the features that install its tools, as
    `{"<feature id>": {<options>}}`, so a feature id is written in one file
    only.
  - `pipx` lists the pipx tools it adds, by package name and never by version.
    The core's Python feature installs them: the override sets its
    `toolsToInstall` to the sorted union of the lists of the bundles the
    profile selects, and its `installTools` to `"true"`, or leaves it `"false"`
    when no selected bundle adds a tool.
  - `customizations.vscode` holds the `extensions` the bundle owns and the
    `settings` that exist only because of its tools. An extension entry that
    starts with `-` excludes that extension.
  - A bundle whose only tool a Dockerfile step installs has nothing to say in
    its file, which is then `{}`.
  - `aws` is aws-cli, the Session Manager plugin (a Dockerfile step) and
    `aws-sso-util` (a pipx tool). `azure` is azure-cli. `gcp` is the Google
    Cloud CLI (a Dockerfile step). `google-workspace` is the `gws` CLI (a
    Dockerfile step). `k8s` is
    kubectl + helm (minikube disabled via `"minikube": "none"`). `node` is
    TypeScript and ESLint, each feature and each npm package at `latest`
    ([Versions](#versions)). `python` is ruff, mypy, pytest, bandit, pipenv and
    virtualenv, all pipx tools. `terraform` is
    `ghcr.io/devcontainers/features/terraform:latest` (Terraform, Terragrunt
    and tflint, each `latest`).
  - The [`bundles` key](profiles.md#bundles) is how a profile chooses, and says
    what a profile that leaves it out gets.
  - The Dev Containers CLI reads the override config in place of this file and
    does not merge the two, so the override sets `features` to the core and the
    bundles of the profile, and a bundle left out is not installed. It also
    merges what the bundles own into `customizations.vscode`: the extensions
    are the core's list and then each bundle's, in the canonical order of the
    bundles and each once; a `-` entry is dropped when the core or a selected
    bundle lists that extension, so a bundle can claim an extension the core
    excludes; then the ids of the profile's `extensions`, each once, so an id
    the core or a bundle already lists is not repeated and the spelling it was
    first listed with is the one kept, while an id the profile lists undoes a
    `-` entry that excludes it, the profile being the last word; and the
    settings are merged by their top-level key, where a key
    that two sources set to different values is refused naming both sources and
    the key, and an object value is compared whole, as [ADR
    0004](adr/0004-bundles-and-tool-ref.md) says.
    A config folder with no `bundles` folder cannot be built, because every
    build reads the bundle files of its config. [The two rules a
    build adds](profiles.md#cross-field-rules), one for such a config and one
    for an EC2 engine, are in the profile reference.
  - The tools the Dockerfile installs, `gws`, `gcloud` and the AWS
    session-manager plugin, are in a container only when its profile selects
    the bundle that owns them, `google-workspace`, `gcp` or `aws`
    ([`bundles`](profiles.md#bundles) says what a profile gets when it lists
    none).
- The AWS `session-manager-plugin` is installed by the Dockerfile's second `RUN`
  layer, for the `aws` bundle, rather than by a devcontainer Feature: no
  registry Feature for it exists.
  - The spec originally named
    `ghcr.io/devcontainers-extra/features/aws-ssm-session-manager-plugin:1` as
    the mechanism, but that Feature has never existed in any registry, and the
    only two personal repositories that come close are either unresolvable on
    `ghcr` or unmaintained since 2024-06-27, so `CLAUDE.md`'s dependency-trust
    rule rules them out.
  - The step fetches the package over TLS from AWS's own S3-hosted download path
    and verifies its detached signature with `gpg --batch --verify` before
    `dpkg --install` ever runs, failing the build on any verification error.
  - The trust anchor is AWS's publisher signing key, embedded in the Dockerfile
    and pinned by fingerprint `7959637124CE093AD501D47A2C4D4AFF6F6757EE`
    (`devcontainer_config.plugin_install` carries the same pinned values so a
    test can assert the Dockerfile has not drifted from them).
  - No package checksum is pinned: the download always targets AWS's moving
    `latest` path, so a checksum pinned against today's build would break every
    future rebuild the moment AWS publishes a new plugin version at that same
    URL.
  - The signing key's fingerprint is stable across releases, so verifying the
    signature against it is what gives the install provenance without freezing
    the plugin version.
  - The plugin runs at build time, not `postCreateCommand`, so it ships inside
    the immutable image.
  - `devcontainer_config/transport.py` shells out to it by relying on it being
    on `PATH` for the non-root `vscode` user (work unit `E5-F3-S1-T2`, operator
    ruling signed at commit `9a38c703adda210e27c2c34607cb1a09a4d63378`).
  - The azure CLI, the azure engine's own cloud CLI, needs no such custom step:
    a registry feature for it exists,
    `ghcr.io/devcontainers/features/azure-cli:latest`, and the `azure` bundle
    above carries it.
- The `gws` CLI of the `google-workspace` bundle is installed by the
  Dockerfile's step for it, not by a feature: the `gh-release` feature that
  installed it checked nothing.
  - The step fetches the release archive over TLS from the release's own
    download address together with the checksum file its release publishes,
    and runs `sha256sum -c` on the published file before anything is
    installed, so an archive that no longer matches its release's own
    checksum fails the build. This is integrity, not authenticity (decision
    D52): a release that replaces the archive and its checksum file together
    passes, which is the limit a checksum of the release's own making has.
  - No version is pinned: the download always targets the release's
    `releases/latest/download/` address, whose asset names carry no version,
    and the step maps the machine's architecture to the machine name of the
    asset (`amd64` to `x86_64`, `arm64` to `aarch64`), refusing any other.
- The IaC engine is Terraform, licensed BUSL-1.1. Where the `terraform` bundle
  is selected, the installed Terraform and Terragrunt versions satisfy the
  floors `>= 1.10` and `>= 1.1.3` respectively.
- Features contribute VS Code extensions of their own, merged with the
  `customizations.vscode.extensions` list: the container image's
  `devcontainer.metadata` label records which feature added which.
  - The aws-cli feature contributes `AmazonWebServices.aws-toolkit-vscode`,
    which nothing here uses: nobody signs into it, so its explorer sat on a Sign
    in button, and it shows a telemetry notice on first activation, on every
    rebuild anew because the acknowledgment lives in `data/`, which is
    deliberately not persisted.
  - The `-`-prefixed entry in the extensions of the `aws` bundle is the spec's
    opt-out and keeps the feature (the CLI is used) while dropping its
    extension. The entry is the bundle's because the feature is, and the
    toolkit's `aws.*` settings are gone with the extension.
  - The `node` feature adds the ESLint extension, which only the `node` bundle
    uses, so the core excludes it with a `-` entry and the `node` bundle lists
    it, which a container that selects the bundle reads as a claim. The core
    excludes `ms-python.autopep8` in the same way, since Ruff formats and the
    `python` bundle brings it. [The profile
    reference](profiles.md#bundles) says what a profile without that bundle
    has.
- The versions a build resolves are the committed feature lockfile's,
  `.devcontainer/devcontainer-lock.json` ([The feature
  lockfile](#the-feature-lockfile)). Neither that file nor this one holds a
  feature at a release: every feature is at its `latest` tag, and the Python
  feature's `version` option is the one pin ([Versions](#versions)).
- uv is a feature because `make lint` runs every linter through `uvx` or
  `uv run`, so without it the target fails at the tool rather than on findings,
  and nothing else installed it: not a feature, not `project-setup.sh`.
  - The feature installs the release tarball from `astral-sh/uv` directly, and
    both `uv` and `uvx` land in `/usr/local/bin` for the container user.
- `"shutdownAction": "none"`: the container is NOT stopped when the VS Code
  window closes or the connection drops.
  - Applies in both modes; on the remote engine this is what makes sessions
    survive laptop shutdowns.
- `runArgs` names the container `general-dev` and stamps it with
  `devcontainer.project=general-dev`.
  - The file is static, and `tests/test_devcontainer_static.py` holds it to
    that: it takes no value from the folder of the checkout or from the host,
    so it is the same on every machine, and the project's name in it is the one
    `devcontainer_config.repo.PROJECT_NAME` defines.
  - The label is what the Makefile targets match on. A container VS Code makes
    from this file alone has no profile, so no target selects it by profile.
  - `make build PROFILE=<name>` renames the container `general-dev-<name>` in
    the override it lays over the file, and stamps `devcontainer.profile` and
    `devcontainer.profile.ref` beside the project label.
  - The build passes the project and profile labels as id-labels. Any
    `--id-label` replaces the CLI's defaults, which name the folder, and a
    build names no folder: a container is attached to by its name.
- Terminals default to a `tmux` profile that attaches to a shared session
  (`terminal.integrated.profiles.linux`).
  - VS Code terminates terminal processes when the window closes, so this is
    what keeps a Claude session or long build alive across a disconnect;
    terminal persistence alone only restores the tab and its scrollback.
  - The `tm-session-*` and `tm-window-*` commands that drive it are defined in
    `.devcontainer/tmux-commands.sh` and sourced by postCreate; `tm-help` lists
    them, and `tm-` plus Tab discovers them.
  - `tmux: pick session` is a second profile that runs `tm-session-pick`, which
    lists the sessions that exist and opens the one you name: a VS Code profile
    is fixed configuration written when the container is built and cannot
    enumerate sessions created later.
  - A plain non-persistent shell is the `zsh` profile.
- Keybindings are the one part of the terminal experience `devcontainer.json`
  cannot carry.
  - `customizations.vscode` takes `settings` and `extensions`, both of which the
    server applies inside the container, but a keybinding is resolved by the
    window on the developer's machine, and VS Code exposes no setting that
    changes what the terminal sends for a chord.
  - Shift+Enter therefore reaches the shell as a bare `\r`, indistinguishable
    from Enter, and Claude Code submits instead of inserting a newline.
  - `/terminal-setup` fixes exactly this by writing a
    `workbench.action.terminal.sendSequence` binding that sends `ESC CR`, but
    run from a container terminal it writes
    `~/.config/Code/User/keybindings.json` *in the container*, which nothing
    reads, and reports success.
  - `.devcontainer/vscode-keybindings.json` holds the binding and
    `make keybindings` merges it into the editor's real `keybindings.json` on
    the host, refusing to run if it detects `REMOTE_CONTAINERS`, `DEVCONTAINER`
    or `CODESPACES`.
  - It appends only, keeps the pre-existing file as
    `keybindings.json.pre-devcontainer.bak`, and fails rather than overwrite a
    `shift+enter` binding that already exists with other arguments.
  - `VSCODE_USER_DIR` overrides the location for Insiders, Cursor or a portable
    install; `VSCODE_APP_DIRNAME` overrides just the application folder.
  - tmux is not involved in the failure: it forwards `ESC CR` to the pane intact
    at every `escape-time`, because the two bytes arrive in one write and the
    timer that would split them never starts.
- `terminal.integrated.persistentSessionReviveProcess` is `never`.
  - VS Code restores a persisted terminal by relaunching its executable without
    the args it was started with, so a tab launched as
    `tmux new-session -A -s main zsh` came back as bare `tmux`, which does not
    attach to anything: it created a fresh auto-numbered session.
  - They accumulated one or more per reattach, and the tmux server outlives the
    connection, so they never went away.
  - The evidence was in `~/.vscode-server/data/logs/*/ptyhost.log`, where every
    restore logged `args undefined` next to the profile launches that logged
    full args, and each one matched a numbered session to the second.
  - `never` switches off recreating a dead process; reconnecting to a live one
    is unaffected.
  - Nothing is lost, since scrollback lives in tmux via `history-limit`, not in
    VS Code's replay buffer.
  - Because it is a setting, it reaches a container only when VS Code seeds
    `data/Machine/settings.json`, which is on a rebuild.
- `.devcontainer/tmux.conf`, installed to `~/.tmux.conf` by postCreate, turns
  the mouse on so the wheel scrolls and clicks select, raises tmux's own
  scrollback from its 2000-line default, lists every session on the status bar,
  and sets `default-shell` so windows open zsh rather than the account's login
  shell.
  - postCreate rewrites that line with the zsh it resolved, because the
    committed file cannot know where zsh was installed.
- `postAttachCommand` runs `resmon-disks.py`, which points the Resource Monitor
  extension at the device behind the workspace.
  - resmon filters by device rather than mount point and the device differs per
    host, so both the mount and its device are resolved at run time.
  - Every engine mounts the checkout volume at `/workspaces`, so that is the
    filesystem, not the container's overlay.
  - Unset, `RESMON_DISK_MOUNTS` therefore resolves to the shallowest mount at or
    under `/workspaces`, which is `/workspaces` itself.
  - `RESMON_WORKSPACES` moves where that is searched.
  - "Reportable" means the source names one filesystem, not that it names a
    device file: the extension keeps the filesystems whose source string appears
    in `resmon.disk.drives`.
  - A bind mount reports a driver name (`mac` for virtiofs on macOS) that
    matches exactly one of them, while `/tmp` is a tmpfs reporting `none` or
    `tmpfs` for several unrelated filesystems at once and would show up
    unlabelled or matching all of them.
  - A source is checked by whether every mount sharing it is the same filesystem
    (`st_dev`), which accepts a device Docker bind-mounts repeatedly, as it does
    for `/etc/hosts`, and fails on an ambiguous one rather than writing that
    entry.
  - It runs on attach rather than in postCreate because VS Code writes its
    settings file after postCreate, and it never creates that file: doing so
    stops VS Code seeding it and leaves the container with no profiles or editor
    settings at all.
  - The device of a mount is read with the `df` found on `PATH`, started by its
    absolute path. A container with no `df` on `PATH` is refused with exit code
    1 and a message that names `df` and the mount it could not read.
- The hook names that script as `$HOME/.local/bin/resmon-disks.py`, not by a
  workspace-relative path, and `configure_resmon_disks` in postCreate links it
  there.
  - Only postCreate is run by the devcontainer CLI, which knows
    `workspaceFolder` and runs it there; `postAttachCommand` is run by VS Code,
    and the workspace is a clone in a volume with no local path on every
    engine, so the window attaches to the container by name.
  - An attached container carries no `workspaceFolder` in its metadata for the
    extension to run hooks in, so the hook runs in the home directory: a
    relative path resolved to `~/.devcontainer/resmon-disks.py`, and every
    attach ended in `postAttachCommand … failed with exit code 2` and no disk
    figures.
  - postCreate verifies the link by running it as the container user, so a
    broken one fails the build instead of every attach.
- The definition holds no `mounts` of its own: the override puts
  `vscode-server-general-dev-<name>`, labeled
  `devcontainer.persist=vscode-server`, over `/home/vscode/.vscode-server/bin`,
  and `vscode-extensions-cache-general-dev-<name>`, labeled
  `devcontainer.persist=vscode-extensions-cache`, over
  `/home/vscode/.vscode-server/extensionsCache`
  ([Creating the container](#creating-the-container) says how the build makes
  them, and [one container for each profile](#one-container-for-each-profile)
  names all four of a profile's volumes).
  - VS Code installs its headless server there by piping ~200 MiB from the
    laptop into the container, which crosses the SSM tunnel on the remote
    engine: 252s at 836 kB/s in a measured build.
  - The volume outlives the container, so a rebuild finds `bin/<vscode-build>`
    already present, and the extension's check (`test -d`) skips the transfer
    entirely.
  - One volume is this profile's alone, and only `bin/<build>` is
    on it: the port and token files that would collide between containers are
    under `data/`, which each container keeps to itself.
  - `configure_vscode_server_dir` in postCreate aborts the build if that path is
    not a mount point, so a config that stopped mounting it cannot go unnoticed,
    and then proves the container user can write it.
  - It chowns nothing: the Dockerfile owns that, and a chown running after VS
    Code has already tried to install the server is too late to be the fix.
  - A volume that an earlier build left root-owned with content in it keeps that
    ownership, since Docker only initializes an empty one, and the write check
    is what says so.
  - The target is a literal path there because no devcontainer variable resolves
    to the remote user's home and `${containerEnv:HOME}` is empty in this image;
    postCreate composes the same path from `/etc/passwd` instead, which is what
    makes the mismatch detectable.
  - A rebuild keeps it, and `make clean PROFILE=<name>` removes it with the
    Claude state volume ([a volume with no
    container](#a-volume-with-no-container) says what a clean removes).
- `postAttachCommand` also runs `vscode-settings-sync.py`, ahead of the resmon
  hook and sequentially so the two never write the settings file at once.
  - VS Code writes `data/Machine/settings.json` from
    `customizations.vscode.settings` only when that file is absent, so before
    this an edit to `devcontainer.json` reached a container only by creating
    one.
  - The hook merges the settings that file declares into the existing copy on
    every attach: keys VS Code or a feature put there are left alone, and a key
    removed from `devcontainer.json` is not removed from the container, which
    still needs a rebuild.
  - It never creates the file, for the same reason the resmon hook does not.
  - It locates the config by the one `\*/.devcontainer/devcontainer.json` under
    `/workspaces`, since an attached container gives a hook no workspace path,
    and fails when that is not exactly one file; `DEVCONTAINER_CONFIG` names it
    directly.
  - A profile that declares a `postAttachCommand` of its own gets it after these
    two hooks: the override writes the definition's command, then the profile's,
    joined with `&&`, so the hooks run first and the profile's command runs only
    when both succeeded, and its own failure fails the hook visibly. A profile
    that declares none runs what the definition has always run.
    ([postAttachCommand](profiles.md#postattachcommand) is the profile's side.)
- `extensionsCache` is on a second volume,
  `vscode-extensions-cache-general-dev-<name>`, this profile's own like the
  first.
  - Without it VS Code copies the extension packages it has cached on the laptop
    into each new container over the docker connection, 23.4s in and 11.2s
    tarring them back in a measured build, both across the tunnel on the remote
    engine.
  - Kept between containers, the packages are already there.
- `data/` and `extensions/` are deliberately not on a volume.
  - VS Code seeds `data/Machine/settings.json` from
    `customizations.vscode.settings` only when that file does not exist, so
    persisting `data/` would freeze the in-container settings.
  - `extensions/` is what VS Code installs from the cache, 6s for 19 of them in
    a measured build, so persisting it would only risk a set that no longer
    matches the server build.
  - `DEVCONTAINER_VSCODE_SERVER_VOLUMES` names the directories postCreate
    expects to find mounted.
- `make reopen PROFILE=<name>` seeds that volume before it opens the window, and
  `make vscode-server PROFILE=<name>` does it on demand.
  - The build to fetch is only knowable on the laptop, since VS Code updates
    itself between container builds, so postCreate cannot have seeded what the
    next attach will look for: `code --version` line 2 is the build, the
    platform comes from `uname` in the container, and the tarball is fetched
    from `VSCODE_UPDATE_URL` inside the container, off the tunnel.
  - A measured cold seed took 31s for download and extraction of 635 MB, against
    252s for VS Code's own transfer.
  - It verifies the `commit` in the delivered `product.json` before moving it
    into place, extracts beside the target so an interrupted fetch leaves no
    half-server where the extension probes, and does nothing when the build is
    already present.
  - An entry that is present but not a usable server is removed first, unless a
    process is running from it: a VS Code window attached to a local container
    it created itself mounts the host's server cache at `/vscode` and writes a
    symlink to it into the volume, which dangles in every container built
    without that mount, invisible to `test -e`, which follows links, yet enough
    to make the final `mv` refuse and fail the seed on every attach.
  - `SKIP_VSCODE_SERVER_SEED=1` opens the window without it.
  - It then prunes builds nothing needs: VS Code never deletes the server it
    stops using, and each is around 635 MB, so one arrives per VS Code update
    and none leave.
  - A build a process in the container is running is kept, since that is the
    server the current window is talking to, and every removal is reported.
  - The volume at the server directory is this profile's own, so a build no
    process in this container runs is this profile's to prune. The prune reads
    the volume's name from this container's own mount at the server directory,
    asks docker which other containers mount it, and skips while there is one,
    naming it in the log: the ask answers none for a per-profile volume, and
    protects the unlabeled shared pair a container built before per-profile
    volumes mounted while a container of another profile still mounts it. A
    container with no named volume at that directory is not pruned either.
  - The window itself opens on every engine as an attached container, named by
    the container and the docker context, never as a dev container built from
    the local folder.
- Git repo detection: `git.autoRepositoryDetection: "subFolders"` +
  `git.repositoryScanMaxDepth: -1` +
  `git.openRepositoryInParentFolders: "never"`.
  - Every nested repo under the workspace root is detected at any depth, and
    nothing outside the workspace is ever adopted.
  - Gitignored clones are found too: the extension's traversal filters on folder
    name, excluding `.git` and `git.repositoryScanIgnoredFolders`, and never
    reads `.gitignore`.
  - Nothing sets `git.scanRepositories`, because there is nothing to list.
  - Clone into `repos/`, or anywhere else under the workspace.
  - Workspace settings override the devcontainer defaults, so both files carry
    the same values.
- That scan only runs at window open.
  - Between scans the extension watches for new `.git` directories, but discards
    any path already inside an open repository, and both the workspace root and
    every clone under it are open repositories.
  - `configure_repo_detection` in postCreate defeats that by writing
    `.gitmodules` files: `repos/` in the workspace root, plus one entry per
    nested repository in whichever repository encloses it.
  - A path declared as a submodule path is the one case the extension's lookup
    skips, so the clone is left unclaimed and opened on its own.
  - No gitlink is written, so every `git submodule` command stays a no-op, and
    the files are generated rather than committed so a rebuild recreates them.
  - `DEVCONTAINER_REPOS_DIR` and `DEVCONTAINER_REPO_SCAN_IGNORE` control the
    directory and the folders the walk prunes. The default of the second is the
    list `git.repositoryScanIgnoredFolders` holds, so the walk and the scan skip
    the same folders, and a test fails when the two lists differ.
  - That walk is a snapshot of what exists when the container is built: `repos/`
    is declared as a whole directory, so anything cloned there later is still
    picked up immediately, while a repository cloned later *inside another
    clone* waits for the next window open.

## Versions

Every tool the container installs is the latest at build time, except that the
base image and Node are the latest LTS, which is not always the newest release,
and that Python is the newest line its feature can verify ([the Python line
section](#the-python-line-is-the-newest-one-its-feature-verifies) says which and
why). No file of this repository pins a version: what a build resolves is what
the feature lockfile records ([The feature
lockfile](#the-feature-lockfile)). A `tool_ref`
pins the definition of the container, the files of one release, and the
versions those files resolve to, since the release carries its own lockfile
([A pinned `tool_ref`](#a-pinned-tool_ref)).

- The base is the latest Ubuntu LTS,
  `mcr.microsoft.com/devcontainers/base:ubuntu`, which is published for arm64
  and x86_64. The tag `ubuntu` moves to each new LTS, where a codename or a
  number stays on one release. The remote scripts seed a workspace volume from
  the same image (`CLONE_IMAGE`), and `tests/test_latest_versions.py` fails
  if the two names differ.
- Every feature id, in the core and in each bundle, ends in the `latest` tag.
  Every option that picks a release says `latest`, and Node says `lts`, the
  latest LTS release. `none` marks an option that adds nothing: for
  `npmVersion` it leaves npm as Node ships it, and for `minikube` it skips
  minikube. The same test fails on any other tag and on an option that names a
  number, apart from the `version` of the Python feature, which is the one pin
  below. A feature is given a `version` only where its manifest declares one:
  `common-utils` declares none, so the core gives it none.
- The Python feature installs the line its `version` option names and not
  `latest`, and installs no tool of its own: the `python` bundle adds the tools.
  [The Python line section](#the-python-line-is-the-newest-one-its-feature-verifies)
  says what bounds the option. A build refuses an image whose interpreter the
  feature did not verify ([the refusal](#a-build-refuses-an-interpreter-the-feature-did-not-verify)).
- pnpm is `latest`. The Node feature has no option that names a release of
  yarn: `installYarnUsingApt` is `false`, so the feature sets yarn up itself,
  with Corepack where the Node release ships it and as Yarn Classic from npm
  where it does not, which is every Node release from 25 on. The Node LTS of a
  build is one of them, so yarn is Yarn Classic, at the release npm resolves for
  it.
- The Dockerfile steps that install the Session Manager plugin, `gws` and
  `gcloud` fetch what their vendors publish at that moment, and check what
  they install ([Definition](#definition)).
- The tools that a feature installs, `eslint` and `typescript` among
  them, are not checked against a signature by this repository's code, unlike
  the Dockerfile steps above, which check what they install.
- The engine VM that hosts Docker on a remote engine runs its own Ubuntu
  release, which its requirements page names ([EC2](ec2-requirements.md),
  [azure](azure-requirements.md), [gcp](gcp-requirements.md)), and that release
  is independent of the container base image, so a container of a newer Ubuntu
  runs on an older host.

### The feature lockfile

`.devcontainer/devcontainer-lock.json` is committed, and it is the record of
what `latest` resolved to when it was last updated: the `version`, the
`resolved` reference and the `integrity` digest of every feature
`devcontainer.json` and the bundle files request, written by the devcontainer
CLI and never by hand. The files still ask for `latest`; the lock is the
record, not a pin, and it is brought back in step with the files through a
reviewed pull request.

Every build honors it. The build hands the CLI a copy of the configuration
with the subset of the lock that this build resolves beside it
(`devcontainer_config.cli lock-subset`), and passes `--frozen-lockfile`, so
the CLI installs exactly the recorded versions and refuses the build when the
lock it computes for the features it resolves differs from the file it was
given: a feature missing from the lock fails the build, and so does an entry
the build does not resolve. The CLI reads a lockfile from beside the
configuration it is given, and a subset of the union can never match the
union file, which is why the build materializes the subset beside a copy and
never points the CLI at the committed file itself, and why nothing it does
writes into the checkout or into the export of a pinned `tool_ref`. A feature
missing from the lock fails the consistency tests as well, and so does an
entry no file requests: removing a feature from a configuration file removes
it from the lock in the same change.

To regenerate the lock, make a throwaway copy of `.devcontainer` whose
`devcontainer.json` declares the union of the features, the core file's
`features` plus each bundle file's, which is the same set the consistency
tests read, and build it once with the CLI: the CLI writes the lock beside
the configuration when it resolves, before the build installs anything, so
the copy's `devcontainer-lock.json` is there to commit even when the build
itself is stopped. Commit that file as the pull request's only change, and
CI builds it: both CI selections of bundles resolve their features under
`--frozen-lockfile`, so a resolved version that fails to build never lands.

### npm is the one that ships with Node

The Node feature's `npmVersion` is `none`, so the container uses the npm that
ships with Node LTS and not the latest npm. Besides Python, which is the newest
line its feature can verify ([the Python line
section](#the-python-line-is-the-newest-one-its-feature-verifies) says why), it
is the one tool that is not the latest, and the base image and Node are the
latest LTS. In a throwaway `node:lts` container, the latest npm (12.2.3 was what
`latest` resolved to) left Claude Code with a "native binary not installed"
error after `npm i -g`, and the npm that Node LTS ships (11.21.3) did not.
`tests/test_latest_versions.py` pins the value, and it is to be revisited when
the latest npm installs Claude Code.

### The golden of the core's features

`tests/data/core-features.json` is the committed copy of the `features` block of
the core file, ids and options, so a change to what every container installs
shows in a diff of it, and a test fails when the two differ. Rewrite the golden
after reviewing a change with:

```sh
jq .features .devcontainer/devcontainer.json > tests/data/core-features.json
```

### The Python line is the newest one its feature verifies

For Python 3.14 and later the Python feature verifies a download only with
cosign, and for that it asks python.org for two files of the release,
`Python-<release>.tgz.sig` and `Python-<release>.tgz.pem`. HEAD requests to
python.org answered 200 for a `.sig`, a `.crt` and a `.sigstore` and 404 for the
`.pem` of every release that was checked, 3.13.0, 3.13.9, 3.14.0, 3.14.4,
3.14.11 and 3.15.3, so the feature cannot verify a release of 3.14 or later
whatever its patch release is. It installs the interpreter anyway, prints a
warning line that says so, and the devcontainer CLI still exits 0. A build with
the version pinned to the line 3.14 resolved 3.14.11 and printed that line, and
an excerpt of its log is kept as a fixture
(`tests/data/python-feature-unverified-install-3.14.11.txt`). For a line below
3.14 the feature verifies the download with GPG, and a failure there ends the
build with no warning line.

The image therefore installs the 3.13 line, the newest the feature verifies, and
not `latest`, which resolves to the newest release. The `version` of the Python
feature in `.devcontainer/devcontainer.json` names it. `.python-version` is the
line `uv` uses for this repository's own environment and is unrelated to the
image's interpreter, so a bump of that file does not move the image.
`tests/test_latest_versions.py` fails unless the `version` is written as
`major.minor`, is below the first line the feature cannot verify, 3.14, and is
not below the floor of `requires-python` in `pyproject.toml`. Moving the image to
3.14 waits for the feature, or another way to install the interpreter, to verify
it, and the bound in `tests/python_version_support.py` moves with that.

### A build refuses an interpreter the feature did not verify

The Python feature prints a warning line when it installs an interpreter it did
not verify, and [the Python line
section](#the-python-line-is-the-newest-one-its-feature-verifies) says when and
what was measured. Every target that builds the image (build, up, rebuild and
the no-cache forms, on every engine and with or without a `tool_ref`) runs
`devcontainer up` through one function, `rd_devcontainer_up` in
`.devcontainer/remote-docker/lib.sh`. It relays each stream of the CLI's output
as the CLI writes it, so each stream keeps the CLI's order and the order between
the two streams is not kept. With both streams relayed the CLI's stdout is not a
terminal, so the CLI writes the plain log it writes in CI and not the terminal
progress view. That was read from the source of the pinned release and has not
been run on a terminal here. A process the CLI leaves running with its output
still open delays the end of the build until it exits. When the CLI exits 0 and
its log holds that warning, the build is refused and fails. The refusal quotes
the line, names the container and the image the run made, and removes nothing.
The CI job that builds an image runs `make build PROFILE=<name>`, so it refuses
the same way and has no separate step that reads the log. No setting lets an
unverified interpreter through.

What to do when the build is refused depends on what builds the image:

- For a profile that sets no `tool_ref`, building again changes nothing for a
  release of 3.14 or later. The `version` of the Python feature in this
  checkout's `.devcontainer/devcontainer.json` has to name a line below 3.14,
  which the feature verifies with GPG and ends the build when that fails, and
  the golden follows ([the golden of the core's
  features](#the-golden-of-the-cores-features)).
- A profile that sets a `tool_ref` is built from the `.devcontainer` of that
  release and not from this checkout's, so a change to this checkout does not
  reach it ([a pinned `tool_ref`](#a-pinned-tool_ref)). Point `tool_ref` at
  `devcontainer--v3.4.3` or a later release, the first whose Python feature
  names a line below 3.14. Every release from the floor to the one before it
  gives the feature `latest`, so a profile that names one of them is refused
  until its `tool_ref` is changed.
  `tests/data/python-feature-by-release.json` lists the `version` of the Python
  feature in each release, and a test holds the first release that carries the
  pin to it.
- A build of such a line or release that still prints the warning means
  python.org or the feature changed.
- Once the `version` names a line the feature verifies, or the `tool_ref`
  names a release that carries the pin,
  `make rebuild-no-cache PROFILE=<name>` removes the container, its workspace
  volume and the image, keeps the Claude state volume, and builds again without
  the cache, so the feature runs its check again. A plain
  `make rebuild PROFILE=<name>` can reuse the cached layer that installed the
  interpreter, and then the feature does not run and the log holds no warning. A
  plain `make build PROFILE=<name>` is refused while that container is there,
  and the rebuild its refusal names can reuse the cache too.
- `make clean PROFILE=<name>` removes the container, both volumes and the image
  and builds nothing. It does not clear the build cache either, so the next
  build after it is `make build-no-cache PROFILE=<name>`.

A build whose CLI exits non-zero reports the CLI's own status, whatever its log
holds. When that log holds the warning, the failure adds a note that quotes the
line and names `make rebuild-no-cache PROFILE=<name>`, because the layer that
installed the interpreter is normally cached by the time a later step fails. The
note also says why building again cannot verify such an interpreter and what to
set instead.

`Dev Containers: Rebuild Container` in an editor builds the same Python feature
from the repository's `devcontainer.json` and not from a profile's override
configuration, so its bundles can differ, and it runs without this check: the
check is in `rd_devcontainer_up`, which only the targets above run.

## What owns each tool, extension and setting

Every tool, every extension and every group of settings of a container has one
owner, the core or a bundle, and a reason to be there. The table lists them all,
and `tests/test_bundle_ownership.py` reads it against the files: an entry that
a file holds and the table lacks fails, and so does an entry that no file backs.
An id the profile's `extensions` list holds is owned by the profile, the one
owner the table cannot carry, since every profiles repository holds its own.

- A tool is what a feature, a pipx entry or a Dockerfile step installs. What
  each feature installs, and the extensions it adds that a source excludes, is
  in `tests/data/feature-contents.json`, so a feature nothing describes fails. The
  tools of a bundle are the commands its probe looks for
  ([`BUNDLE_COMMANDS`](gd-kit.md)), so a tool added to a bundle with no probe
  fails too. What postCreate installs into a running container is not in the
  image and is not listed.
- A group of settings is a namespace that VS Code owns or one that an extension
  owns, as `tests/data/settings-namespaces.json` says. A setting of an
  extension is kept only by a source that lists or excludes that extension, in
  itself or in the core, so a setting cannot outlive its extension.
- Two sources that disagree fail: an extension that two of them list, a setting
  that two of them give different values, and an extension that a bundle
  excludes and another source lists. The core excluding an extension that a
  bundle lists is the claim the bundle makes, so it passes.
- An exclusion has to exclude something: a feature of its own source adds the
  extension, or another source lists it.

| Kind | Item | Owner | Reason |
| --- | --- | --- | --- |
| tool | `python` | core | language runtime |
| tool | `node` | core | language runtime |
| tool | `pnpm` | core | Node package manager |
| tool | `yarn` | core | Node package manager |
| tool | `zsh` | core | login shell |
| tool | `oh-my-zsh` | core | shell setup |
| tool | `gh` | core | GitHub CLI |
| tool | `docker` | core | docker in docker |
| tool | `claude` | core | Claude Code CLI |
| tool | `uv` | core | runs the linters |
| tool | `tmux` | core | persistent terminals |
| tool | `vim` | core | editor in the shell |
| tool | `bc` | core | calculator |
| tool | `nmap` | core | network checks |
| tool | `sipcalc` | core | subnet arithmetic |
| tool | `netcat-openbsd` | core | port checks |
| tool | `jq` | core | JSON in the shell |
| tool | `aws` | aws | AWS CLI |
| tool | `aws-sso-util` | aws | SSO login helper |
| tool | `session-manager-plugin` | aws | SSM tunnel |
| tool | `az` | azure | Azure CLI |
| tool | `gcloud` | gcp | Google Cloud CLI |
| tool | `gws` | google-workspace | Workspace CLI |
| tool | `kubectl` | k8s | Kubernetes CLI |
| tool | `helm` | k8s | Kubernetes charts |
| tool | `eslint` | node | JavaScript linter |
| tool | `tsc` | node | TypeScript compiler |
| tool | `ruff` | python | linter and formatter |
| tool | `mypy` | python | type checker |
| tool | `pytest` | python | test runner |
| tool | `bandit` | python | security scan |
| tool | `pipenv` | python | Python environments |
| tool | `virtualenv` | python | Python environments |
| tool | `terraform` | terraform | infrastructure as code |
| tool | `terragrunt` | terraform | Terraform wrapper |
| tool | `tflint` | terraform | Terraform linter |
| extension | `-ms-python.autopep8` | core | Ruff formats (`python` bundle) |
| extension | `-dbaeumer.vscode-eslint` | core | only node uses it |
| extension | `ms-python.debugpy` | core | Python debugger |
| extension | `ms-python.python` | core | Python support |
| extension | `ms-python.vscode-pylance` | core | Python language server |
| extension | `ms-python.vscode-python-envs` | core | Python environments |
| extension | `ms-azuretools.vscode-containers` | core | container tools |
| extension | `redhat.vscode-yaml` | core | YAML support |
| extension | `streetsidesoftware.code-spell-checker` | core | spelling |
| extension | `wayou.vscode-todo-highlight` | core | TODO marks |
| extension | `anthropic.claude-code` | core | Claude Code |
| extension | `mutantdino.resourcemonitor` | core | resource monitor |
| extension | `wholroyd.jinja` | core | Jinja templates |
| extension | `-AmazonWebServices.aws-toolkit-vscode` | aws | not used here |
| extension | `aws-scripting-guy.cform` | aws | CloudFormation |
| extension | `ms-vscode.azurecli` | azure | Azure CLI commands |
| extension | `dbaeumer.vscode-eslint` | node | ESLint |
| extension | `charliermarsh.ruff` | python | Ruff |
| extension | `HashiCorp.terraform` | terraform | Terraform support |
| setting | `resmon.*` | core | mutantdino.resourcemonitor |
| setting | `terminal.*` | core | built-in |
| setting | `git.*` | core | built-in |
| setting | `python.*` | core | ms-python.python |
| setting | `editor.*` | core | built-in |
| setting | `files.*` | core | built-in |
| setting | `chat.*` | core | built-in |
| setting | `inlineChat.*` | core | built-in |
| setting | `workbench.*` | core | built-in |
| setting | `github.copilot.*` | core | built-in |
| setting | `remote.*` | core | built-in |
| setting | `[typescript]` | node | dbaeumer.vscode-eslint |
| setting | `[javascript]` | node | dbaeumer.vscode-eslint |
| setting | `eslint.*` | node | dbaeumer.vscode-eslint |
| setting | `[python]` | python | charliermarsh.ruff |

## Audit of the settings

Every key of `customizations.vscode.settings`, in the core and in each bundle,
is in the table below, with a class and the evidence for it.
`tests/test_bundle_ownership.py` reads the table against the files: a key that a
file holds and the table lacks fails, so does a kept key that no file holds, and
so does a key the table calls dead or ineffective that a file still holds.

The audit was made against VS Code 1.151.1, and the ids of the auto-approval
policy of the chat tools are read from that release
([Auto-approval of the chat tools](#auto-approval-of-the-chat-tools) says
where). These settings reach the machine
settings of the container ([the definition](#definition) says how), and VS Code
reads that file without the settings registered with the application scope
([Telemetry](#telemetry) says where that leaves the telemetry level). A key that
nothing registers is ignored. The registrations were read in the
workbench of VS Code, in its built-in extensions and in the manifests of the
extensions the container installs.

- `KEEP`: registered with a scope the machine settings honor, which is the
  evidence.
- `DEAD`: removed, because nothing registers the key, its own message
  deprecates it, or the value it held is of another type than the registered
  one and VS Code reads it as absent.
- `INEFFECTIVE`: removed, because it is registered with the application scope.
- `UNSURE`: kept, because the sources could not settle it; the notes under the
  table say what is open. No key has this class now. The class is kept for the
  next audit, and its count stays 0 until a person decides that a key belongs
  in it.
- `window`: the window scope, which is also the scope of a key that gives none.
- `resource`: the resource scope.
- `language`: the language-overridable scope, which a `[language]` block holds
  its settings in.
- `overridable`: the machine-overridable scope.
- `unregistered`: no registration of the key in the sources above.
- `deprecated`: the registration carries a message that deprecates the key.
- `inert`: the key is registered, the value the file held is of another type
  than the registration, and VS Code does not convert it, so the key reads as
  absent and changes nothing.
- `app`: the application scope.
- `see below`: the notes under the table.

| Key | Class | Evidence |
| --- | --- | --- |
| `[javascript]` | KEEP | language |
| `[python]` | KEEP | language |
| `[typescript]` | KEEP | language |
| `chat.agent.codeBlockProgress` | KEEP | window |
| `chat.agent.enabled` | KEEP | window |
| `chat.agent.maxRequests` | KEEP | window |
| `chat.agent.thinking.collapsedTools` | DEAD | deprecated |
| `chat.agent.thinking.generateTitles` | KEEP | window |
| `chat.agent.thinkingStyle` | DEAD | deprecated |
| `chat.allowAnonymousAccess` | KEEP | window |
| `chat.checkpoints.enabled` | KEEP | window |
| `chat.checkpoints.showFileChanges` | KEEP | window |
| `chat.commandCenter.enabled` | DEAD | unregistered |
| `chat.customAgentInSubagent.enabled` | DEAD | unregistered |
| `chat.detectParticipant.enabled` | KEEP | window |
| `chat.editRequests` | KEEP | window |
| `chat.editing.autoAcceptDelay` | KEEP | window |
| `chat.editing.confirmEditRequestRemoval` | INEFFECTIVE | app |
| `chat.editing.confirmEditRequestRetry` | INEFFECTIVE | app |
| `chat.editor.wordWrap` | KEEP | window |
| `chat.edits2.enabled` | DEAD | unregistered |
| `chat.exitAfterDelegation` | KEEP | window |
| `chat.extensionUnification.enabled` | KEEP | window |
| `chat.implicitContext.enabled` | KEEP | window |
| `chat.implicitContext.suggestedContext` | KEEP | window |
| `chat.instructionsFilesLocations` | KEEP | window |
| `chat.math.enabled` | KEEP | window |
| `chat.mcp.assisted.nuget.enabled` | KEEP | window |
| `chat.mcp.autostart` | KEEP | window |
| `chat.mcp.discovery.enabled` | KEEP | window |
| `chat.mcp.gallery.enabled` | KEEP | window |
| `chat.mcp.serverSampling` | DEAD | inert |
| `chat.notifyWindowOnConfirmation` | KEEP | window |
| `chat.notifyWindowOnResponseReceived` | KEEP | window |
| `chat.promptFilesLocations` | DEAD | deprecated |
| `chat.promptFilesRecommendations` | DEAD | inert |
| `chat.renderRelatedFiles` | DEAD | unregistered |
| `chat.restoreLastPanelSession` | KEEP | window |
| `chat.sendElementsToChat.attachCss` | DEAD | unregistered |
| `chat.sendElementsToChat.attachImages` | DEAD | unregistered |
| `chat.sendElementsToChat.enabled` | DEAD | unregistered |
| `chat.tools.eligibleForAutoApproval` | KEEP | window |
| `chat.tools.terminal.autoApprove` | KEEP | window |
| `chat.tools.terminal.autoReplyToPrompts` | DEAD | unregistered |
| `chat.tools.terminal.blockDetectedFileWrites` | KEEP | window |
| `chat.tools.terminal.enableAutoApprove` | KEEP | window |
| `chat.tools.terminal.ignoreDefaultAutoApproveRules` | KEEP | window |
| `chat.tools.terminal.preventShellHistory` | KEEP | window |
| `chat.tools.terminal.terminalProfile.linux` | KEEP | window |
| `chat.tools.todos.showWidget` | KEEP | window |
| `chat.tools.urls.autoApprove` | KEEP | window |
| `chat.undoRequests.restoreInput` | KEEP | window |
| `chat.useNestedClaudeMdFiles` | DEAD | unregistered |
| `chat.viewSessions.enabled` | KEEP | window |
| `chat.viewSessions.orientation` | KEEP | window |
| `chat.viewTitle.enabled` | DEAD | unregistered |
| `chat.viewWelcome.enabled` | DEAD | unregistered |
| `claude-code.shareCodeContext` | DEAD | unregistered |
| `claude-code.telemetry.enabled` | DEAD | unregistered |
| `docker.attachShellCommand.linuxContainer` | DEAD | unregistered |
| `editor.formatOnSave` | KEEP | language |
| `eslint.validate` | KEEP | resource |
| `files.associations` | KEEP | window |
| `files.autoSave` | KEEP | language |
| `git.autoRepositoryDetection` | KEEP | window |
| `git.detectSubmodules` | KEEP | resource |
| `git.detectSubmodulesLimit` | KEEP | resource |
| `git.openRepositoryInParentFolders` | KEEP | resource |
| `git.repositoryScanIgnoredFolders` | KEEP | resource |
| `git.repositoryScanMaxDepth` | KEEP | resource |
| `github.copilot.editor.enableAutoCompletions` | DEAD | unregistered |
| `github.copilot.enable` | KEEP | window |
| `github.copilot.renameSuggestions.triggerAutomatically` | KEEP | window |
| `inlineChat.enableV2` | DEAD | unregistered |
| `inlineChat.finishOnType` | DEAD | unregistered |
| `inlineChat.holdToSpeech` | DEAD | unregistered |
| `inlineChat.notebookAgent` | KEEP | window |
| `python.defaultFormatter` | DEAD | unregistered |
| `python.defaultInterpreterPath` | KEEP | overridable |
| `python.linting.enabled` | DEAD | unregistered |
| `remote.autoForwardPorts` | KEEP | window |
| `remote.autoForwardPortsSource` | KEEP | window |
| `remote.otherPortsAttributes` | KEEP | window |
| `remote.restoreForwardedPorts` | KEEP | window |
| `resmon.disk.format` | KEEP | window |
| `resmon.show.battery` | KEEP | window |
| `resmon.show.cputemp` | KEEP | window |
| `resmon.show.disk` | KEEP | window |
| `resmon.updatefrequencyms` | KEEP | window |
| `telemetry.telemetryLevel` | INEFFECTIVE | app |
| `terminal.integrated.defaultProfile.linux` | KEEP | window |
| `terminal.integrated.enablePersistentSessions` | KEEP | window |
| `terminal.integrated.persistentSessionReviveProcess` | KEEP | window |
| `terminal.integrated.persistentSessionScrollback` | INEFFECTIVE | app |
| `terminal.integrated.profiles.linux` | KEEP | window |
| `terminal.integrated.scrollback` | KEEP | window |
| `workbench.secondarySideBar.defaultVisibility` | KEEP | window |

What the removal of a key changes:

- `chat.agent.thinkingStyle` and `chat.agent.thinking.collapsedTools` carry a
  message that points to `chat.persistentProgress` and
  `chat.persistentProgressVerbosity`, and `chat.promptFilesLocations` carries
  one that announces its removal. The value each held is its registered
  default, so removing them changes no value.
- `claude-code.telemetry.enabled` and `claude-code.shareCodeContext` name keys
  the Claude Code extension does not register, which registers only keys that
  start with `claudeCode.`.
- `github.copilot.editor.enableAutoCompletions` is registered by neither VS Code
  nor the manifest of its built-in Copilot extension. The code of that
  extension names the key three times, in a table of key names, in a table of
  defaults and in a dump for telemetry, and reads it nowhere else, so nothing
  that was read gates completions on it. The separate GitHub Copilot extension
  was not available to read, and no extension list of this repository names it,
  so nothing the container installs is known to register the key.
- Two keys held a value of another type than the registered one, and VS Code
  reads each as absent, so they are removed and no behavior changes:
  `chat.mcp.serverSampling` held a boolean where an object of settings per
  server is registered, and VS Code looks a server up as a property of the
  value; `chat.promptFilesRecommendations` held an array where an object is
  registered, and VS Code reads an array as no recommendation. A third key,
  `chat.tools.eligibleForAutoApproval`, held an array where an object is
  registered in the same way; it is back in the registered form, with a policy
  derived from the ids VS Code registers, which
  [Auto-approval of the chat tools](#auto-approval-of-the-chat-tools) states.
- Four kept keys held a value of another type than the registered one, and each
  was settled against VS Code. `chat.tools.terminal.terminalProfile.linux` is
  an object with a string `path`, or null: VS Code refuses a string, so the
  agent terminal used the default profile, which is `tmux` here, and not the
  `zsh` the value named, and the value is `{"path": "zsh"}`.
  `chat.notifyWindowOnConfirmation` and `chat.notifyWindowOnResponseReceived`
  are one of `off`, `windowNotFocused` and `always`: VS Code migrates a `true`
  to `windowNotFocused`, which is also the default, and the files say that.
  `chat.mcp.discovery.enabled` is registered as an object with a flag per
  source (`claude-desktop`, `copilot`, `windsurf`, `cursor-global` and
  `cursor-workspace`) and no other property, and VS Code migrates a boolean to
  the object with that value for every source. The files hold the object with
  every flag `false`, which is what the migration makes of `false`.

`chat.allowAnonymousAccess` is registered with the window scope and
`included: false`, which leaves it out of the settings registry. It is a boolean
that defaults to `false`, and its registration marks it experimental. It is kept
because VS Code reads it and the file holds the default, so the key pins that
default.

`git.repositoryScanIgnoredFolders` is matched by folder name, and the scan does
not enter a folder that matches. The list names the folders of dependencies and
caches, so a clone named like one of them, or below one, is not found. It does
not name `build`, `dist` or `target`, so a nested repository in a folder with
one of those names stays visible.

### Auto-approval of the chat tools

`chat.tools.eligibleForAutoApproval` holds the auto-approval policy of the chat
tools. VS Code registers it as an object that maps a tool id to a boolean, and
looks a tool up as a property of the value, so a tool named `false` always asks
for approval and a tool the object does not name keeps its default, which is
eligible. The array this file once held did nothing: an array has no property a
tool is looked up in, which is what made it inert.

The policy is derived, not hand-listed. `devcontainer_config.chat_tools` holds
the ids the release registers and the rule, and its `auto_approval_policy()`
computes the object this file holds; the test of the render compares the file
to that output and fails when an id is hand-listed, when one is stale, and
when the policy is dropped.

The rule: a tool must always ask when it starts code running, changes files,
reaches the network, or sets an agent working unattended. Everything else the
release registers is a read or local state and stays eligible. The terminal
settings beside it (`chat.tools.terminal.*`) are the other half of the same
policy: the terminal tool may auto-approve a command by its rules, and its
rules make `git add`, `commit`, `push`, `merge` and `rebase` ask.

The ids are read from the release the audit was made against (above) and from
the manifests that register chat tools: the release's own declarations, the
manifest of the chat extension the release ships, and the manifests of the two
extensions this container installs. A core tool is keyed by its reference name
(`runInTerminal`); a tool of another extension is keyed by the extension id and
the reference name (`ms-python.python/installPythonPackage`). A key the release
does not register is refused, not pruned, so a tool VS Code stops registering
cannot linger, and the ids of a new release arrive by reading that release's
declarations and manifests into the derivation.

The setting cannot restrict every tool. VS Code makes the fetch tool eligible
before it reads this object, so the URLs a fetch may open are governed by
`chat.tools.urls.autoApprove`, which this file sets; `createAndRunTask` asks
because VS Code requires its confirmation in every session; and a tool
registered without a reference name cannot be keyed. The derivation refuses a
key of any of those, because naming one would look like a restriction and do
nothing.

### Telemetry

The telemetry level of VS Code, `telemetry.telemetryLevel`, is a user setting
with the application scope. The machine settings of the container cannot set it,
so no file of this repository does. Set it in the user settings of the VS Code
that runs on the Mac, or by organization policy.

## Provisioning flow (postCreate)

`postCreateCommand` → `postcreate-wrapper.sh` → `.devcontainer.postcreate.sh`:

1. **Wrapper: secrets.** The build seeded `shell.env` into the workspace volume;
   the wrapper sources the local file, and the azure and gcp kinds bootstrap
   from their store when the seeded file is absent (see below). It configures
   the apt proxy when `HTTP_PROXY` is set, and fails fast on any missing input.
2. **Postcreate: configuration.** Installs nothing; everything installable is a
   feature.

   Each step is a function in `.devcontainer.postcreate.sh`, states the
   dependency it needs, and is skipped with a banner when that dependency is
   absent rather than aborting the build.

   The steps the list below marks `required`: the VS Code server volumes handed
   to the container user, because a path that is not a mount point refills from
   empty on every rebuild and a volume an earlier build left root-owned cannot
   be written by the container user;
   - the resmon-disks postAttach link, because `postAttachCommand` runs it
     unconditionally and a container that cannot provide it fails on every
     attach;
   - the vscode-settings-sync postAttach link, for the same postAttach reason;
   - the git hooks step, because a container whose hooks did not install would
     run `git commit` with no secret scan;
   - the hostcreds startup block render, because a container whose shells
     silently lack their credentials is worse than a container that failed to
     create. Each of those aborts the build through `exit_with_error` instead of
     shipping a container missing the guarantee:

   - apt proxy config (root-only, for later manual `apt` use): `HTTP_PROXY` set
   - every npm prefix holding a global CLI handed to the container user: the
     node feature
   - `~/.vscode-server` handed to the container user: the `mounts` volume,
     required
   - `shell.env` sourcing into `.bashrc` / `.zshenv`, plus the hostcreds
     credential-startup block appended to both: `python3` with `PYTHONPATH`
     holding the plugin scripts directory and `packages/gd-kit/src`, required
   - `ccd` / `ccdr` aliases: `claude-code` feature
   - `tm-*` commands sourced into both shells: `tmux`
   - `resmon-disks.py` linked into `~/.local/bin` for postAttach: `python3`,
     required
   - `vscode-settings-sync.py` linked into `~/.local/bin` for postAttach:
     `python3`, required
   - Oh My Zsh theme and options: `common-utils` `installOhMyZsh`
   - host proxy reachability: `HOST_PROXY=true`
   - git settings and credential helper: `git`
   - pre-commit and pre-push hooks, via `make hooks-install`: the workspace
     `.git` directory, required
   - `.gitmodules` per repository, for live repo detection: `git`

   It then hands `$HOME` back to the container user and runs `project-setup.sh`
   as that user.

   The setup script of a profile is not part of this chain: postCreate is over
   before the push that follows the build begins, and it is the push that
   delivers the profile's script into the container and runs it there, as the
   container user, after the project script did run
   ([setup](profiles.md#setup)).

   The npm handover is what lets a globally installed CLI update itself.

   - A feature installs one as root at image build time, so the package
     directory and the scope directory above it
     (`lib/node_modules/@anthropic-ai` for Claude Code) are left owned by root
     and not group-writable, while `lib/node_modules` itself is group-writable
     from the node feature.
   - npm updates a package by replacing its directory, which needs write
     permission on the directory holding it, so the update fails with
     `no write permission to npm prefix` even though the prefix looks writable.
   - Two things follow from that:
     - The prefixes handed over are not only the one `npm prefix -g` reports.
       nvm keeps a prefix per node version, and a CLI can sit under a version
       that is not the active one, so each CLI named in
       `DEVCONTAINER_NPM_MANAGED_CLIS` (default `claude`) is resolved from its
       own executable and its prefix added.
     - The check is a real `mkdir` and `rmdir` as the container user in every
       directory npm writes into: `lib/node_modules`, each scope directory
       inside it, and `bin`, where the executable symlink is replaced. `test -w`
       on `lib/node_modules` passes while the scope directories inside it are
       still root-owned, which reported a successful build and left the update
       broken until someone ran `claude update` by hand.

   Claude Code's settings are the profile's provider, not a file postCreate
   merges: a push writes the provider's template as the container's managed
   settings ([Claude Code](#claude-code)), and postCreate writes nothing into
   `~/.claude/settings.json`.

## Claude Code

The profile's `claude.provider` decides which provider Claude Code calls, and the
container holds nothing else about it.

- The provider's template, `.devcontainer/claude-providers/<provider>.json`,
  becomes `/etc/claude-code/managed-settings.json`, with the variables of a
  `bedrock` profile added ([the managed
  settings](profiles.md#claude-managed-settings)). A push writes it, so changing
  the provider is a push and not a rebuild.
- Claude's state, its login and its history, is under `CLAUDE_CONFIG_DIR`,
  `/home/vscode/.claude-state`, which is the mount of the volume
  `general-dev-<name>-claude` (`devcontainer_config.repo.CLAUDE_STATE_DIR`, one
  constant for both). The volume is not part of the workspace, which is why
  [it outlives the container](#one-container-for-each-profile).
- `anthropic-oauth` has an empty template and no secret. Sign in once from a
  shell in the container, `make exec PROFILE=<name>`, by running `claude` and
  then `/login`. The login lives in the Claude volume.
- `anthropic-api-key` runs `printenv ANTHROPIC_API_KEY` as its `apiKeyHelper`, so
  each request takes the key from the variable the hostcreds startup block
  exports from the profile's secret.
- `bedrock` signs in with the AWS profile of `claude.bedrock` and the Mac's
  session behind it, through `aws.export`; the variables the push sets in the
  template's `env` are the ones [the managed settings
  render](profiles.md#claude-managed-settings) names.
- `zai` and `openrouter` point Claude Code at an Anthropic-compatible GLM
  endpoint, each with the key of its own secret (`ZAI_API_KEY` or
  `OPENROUTER_API_KEY`) read through `apiKeyHelper`.

The `zai` and `openrouter` templates set `tui` to `default`, the classic
main-screen renderer.

- The value matters less than the key being present: Claude Code offers the
  flicker-free fullscreen renderer on startup only while `tui` is unset, so
  declaring it both picks the renderer and retires the prompt and the tip that
  advertises it.

Both templates also map Claude Code's model tiers onto GLM models.

- `ANTHROPIC_BASE_URL` selects the Anthropic-compatible endpoint.
- The `ANTHROPIC_DEFAULT_*_MODEL` entries map Claude Code's model tiers onto
  GLM models: the Opus tier resolves to `glm-5.3` (flagship) and the Sonnet and
  Haiku tiers to `glm-5.3-flash`.
- The `[1m]` suffix opts each model into the 1M-token context window, which
  `CLAUDE_CODE_AUTO_COMPACT_WINDOW` sizes to match.
- Choosing a model inside Claude Code therefore chooses a GLM model:
  `/model opus` (or `claude --model opus`) runs the flagship, `/model sonnet`
  runs Flash, and `/status` shows which one is active.
- The key itself is never stored in the file: `apiKeyHelper` runs `printenv`
  on the secret's name, so each request pulls the credential from the
  environment variable the hostcreds startup block exports, and an unset
  variable fails the request instead of falling back.

## Guarding unpushed work

A workspace volume holds a clone, and whatever in it exists nowhere else goes
when the volume does. A clean and a rebuild therefore run the guard on a
container that exists, on every engine, before they remove it, and stop when it
finds work that is not safe. With no container there is nothing to run it in,
and [a volume with no container](#a-volume-with-no-container) says what they do
then.

- The guard walks every directory under the workspace that holds a `.git` entry,
  a directory or a gitfile, so each clone under `repos/`, each linked worktree
  and each submodule counts as a repository. It also finds every bare
  repository.
- A bare clone behind a gitfile is read. With `repos/<name>/.bare` and a
  `repos/<name>/.git` that holds `gitdir: ./.bare`, the folder with the gitfile
  is the repository, and each linked worktree beside it is a repository of its
  own. A bare repository has no work tree, so it has no status, and its
  branches and its `HEAD` are checked as any repository's are, a branch that
  worktrees share being reported once. The `.bare` folder is that repository's
  git directory, as the folder of a clone made with `--separate-git-dir` is its
  clone's, so neither is reported on its own.
- What the folder of a bare repository holds besides its `.git`, its git
  directory and the repositories in it, at any depth (a linked worktree, a
  nested clone), is reported as `UNCOMMITTED`, one line to an entry, since no
  repository tracks it and it goes with the volume: a link is an entry and is
  not followed, and a folder that holds only empty folders is not reported. A
  folder that only holds a repository is read entry by entry, so a file beside
  the repository in it is named by its path from the folder of the bare
  repository.
- A bare clone's remote-tracking refs say which commits a remote holds. One made
  with `git clone --bare` has none until `remote.origin.fetch` is set and
  fetched, so until then each of its branches is reported as holding commits
  that no remote ref contains, and each of its tags is reported as a tag whose
  commit no remote ref contains. Each branch also needs its upstream set, or it
  is reported as having none.
- It reports `UNCOMMITTED` for a change `git status` shows, tracked or not and
  not ignored. It lists every untracked file whatever `status.showUntrackedFiles`
  says, and every change inside a submodule whatever `diff.ignoreSubmodules` and
  `.gitmodules` say.
- It reports `NO_UPSTREAM` for a local branch with no upstream, or whose
  upstream no longer exists; and `UNPUSHED` for commits that no remote ref
  holds, on each local branch and on a detached `HEAD`.
- It reports `STASHED` for a stash, which lives in the repository alone and goes
  with the volume. It asks for the stash ref and not `git stash list`, which
  refuses to run in a bare repository, so the stash of a bare clone behind a
  gitfile is found too, and so is one whose log has expired. Linked worktrees
  share one stash, so it is reported once, for the first of them that is walked,
  as a branch they share is.
- It reports `UNPUSHED_TAG` for a tag whose commit no remote-tracking ref
  contains. It reads no network, so a tag on a commit that a remote-tracking ref
  contains is not reported, whether or not any remote has the tag itself, and
  the commit that counts is the one an annotated tag or a tag of a tag peels to.
  A tag that peels to a tree or a blob names no commit and is not judged. A
  repository with no remote has no remote-tracking ref, so all its tags are
  reported, as all its commits are. The tags are asked for together, however
  many there are, and linked worktrees share them, so they are reported once. A
  clone holds the tags of origin, so a tag that origin has on a commit that no
  branch of origin contains is reported in every clone of it, and
  `ALLOW_UNPUSHED=1` is the way past it
  ([a pinned `tool_ref`](profiles.md#tool_ref) has the clone at a tag).
- It reports `UNCHECKED` for a bare repository that no gitfile under the
  workspace names as its git directory, since git cannot say there which
  commits a remote holds: the repository is named by its path and never called
  pushed. The `.git` of a linked worktree names a folder inside the bare
  repository, which does not count. The report says that the guard cannot look
  inside it, to look at it by hand, since it may be the git directory of a clone
  made with `--separate-git-dir` whose work tree is not in the workspace, and
  that `ALLOW_UNPUSHED=1` skips the guard.
- A finding names the repository and the branch or file names it is about, never
  what a file holds.
- It looks at the clone in the container and at nothing on this Mac. Unless the
  profile pins a `tool_ref`, the local seed carries the checked-out branch only
  ([Creating the container](#creating-the-container), step 6), so a branch that
  is only on this Mac is not in the container and is not flagged.
- Its exit status says which case it is: 0 when everything is pushed, 1 when
  something is not, an `UNCHECKED` repository included, and 2 when it could not
  look. It cannot look when there is no git, when a git call does not answer in
  time, when a setting is refused, when a folder cannot be read, when
  the workspace holds no repository, when a `.git` is not a repository git
  reads as the one in its folder, as an empty `.git` folder and a gitfile that
  points nowhere are not, and when a `.git` that is a folder or a symlink to one
  is one that git reads as bare, as in a clone whose `core.bare` is true, since
  no status can show the files beside it. A workspace that could not be
  inspected is never reported as clean, so a clean or a rebuild refuses on 2,
  saying the workspace could not be inspected, and goes on only with
  `ALLOW_UNPUSHED=1`.
- Each git call has a deadline, so a repository that git cannot read does not
  hold a clean or a rebuild for good. A call that does not answer is ended with
  every process it started, and the guard ends with status 2 and a message that
  names the repository and the git subcommand and holds nothing that git
  printed. `WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS` sets the deadline in whole
  seconds, and `DEFAULT_GIT_TIMEOUT_SECONDS` in `workspace_guard.py` is what it
  is when the variable is not set. A value that is not a positive whole number
  is refused, with status 2 and the name of the variable, before any git call.
  The whole `docker exec` also has the deadline of the host runner
  ([Checking this machine](profiles.md#checking-this-machine) names it). A
  `docker exec` that does not answer within it is a workspace that could not be
  inspected, which is status 2 with the message of the runner, and not
  findings.
- The report is cut at a limit, so an un-ignored dependency folder that lists a
  file for each of its entries does not bury the rest of it.
  `WORKSPACE_GUARD_REPORT_LIMIT` sets the limit, and `DEFAULT_REPORT_LIMIT` in
  `workspace_guard.py` is what it is when the variable is not set. A value that
  is not a positive whole number is refused as the deadline is. The limit
  applies to the findings and to the detail lines under each finding, so that no
  one finding takes the report for itself, and it cuts the list of repositories
  under the line that says all is clean in the same way. A cut report ends with
  a line that says how many findings and how many detail lines were left out,
  the detail lines of the findings left out among them. The cut changes none of
  the verdict: the exit status and the first line are those of the whole
  report, a finding of a kind that is found only past the cut still makes the
  status 1, and the summary of a finding holds the true number of what it lists.
- `docker exec` carries no variable of this machine into the container, so the
  command that starts the guard hands it each of its variables that is set in
  the environment of the `make` command, as `docker exec -e`, one that is set to
  nothing included, so that the guard refuses it by name and does not use the
  default in silence. A clean, a rebuild and `make check PROFILE=<name>` all
  start it so.
- It runs inside the container, from its source on the standard input of
  `docker exec`, so what runs is the copy in the checkout that asked and not the
  one the container was built with. It imports the standard library only, and
  it starts git without `GIT_DIR`, `GIT_WORK_TREE`, `GIT_COMMON_DIR`,
  `GIT_NAMESPACE` and `GIT_INDEX_FILE`, so a process that has set one of them
  cannot turn each folder into the repository that it names, or have each
  status read an index that hides a change.
- `make check PROFILE=<name>` runs the guard alone, and starts a stopped
  container to do it. It behaves the same on a local and a remote engine.
- When it refuses, the message lists the findings and offers two ways on: push
  the work from inside the container (`make exec PROFILE=<name>`), or destroy it
  deliberately with `ALLOW_UNPUSHED=1`.

### What each override skips

Two overrides stand where one blanket stood, and each is named for the one
guard it lifts. `ALLOW_UNSAVED=1` builds deliberately with unsaved changes: the
check of the profile folder that a target which builds or pushes from a profile
makes ([Selecting a profile](profiles.md#selecting-a-profile)), and the check
of `.devcontainer`
([Creating the container](#creating-the-container)). `ALLOW_UNPUSHED=1`
proceeds past an unpushed-work guard: the workspace guards described here,
which a clean or a rebuild given it skips, saying so, and the check for
unpushed commits on a remote engine. Each refusal names the one variable that
lifts it, so a deliberate build with unsaved changes cannot also skip the
guard that stands between a rebuild and the work in the volume.

- Neither skips a profile folder that no commit has touched, since there is
  no ref to record.
- Neither changes what the `devcontainer.persist` label of a volume decides,
  which [a volume with no container](#a-volume-with-no-container) says.

### A volume with no container

The guard runs inside a container, so a profile whose container is gone and
whose volumes remain has nothing to run it in. A clean and a rebuild look at
what is left of the profile, and every check comes before the first removal, so
a refusal leaves both volumes as they were. A build is in the same state, since
it refuses a profile that has a container.

- The workspace volume, `general-dev-<name>`, may hold work that exists nowhere
  else, and nothing has looked at it, so it is not removed unasked. Both targets
  refuse and say so, and `ALLOW_UNPUSHED=1` removes it. A build refuses while it
  exists, naming the same two commands.
- The Claude state volume holds Claude's login and its history, and no work
  that exists nowhere else, so a clean removes it without asking and says what
  it holds. A rebuild leaves it.
- The two VS Code volumes of the profile, `vscode-server-general-dev-<name>` and
  `vscode-extensions-cache-general-dev-<name>`, hold the server builds and the
  cached extension packages, which are fetched again, so a clean removes them
  without asking with the Claude state volume and lists them in its inventory,
  and a rebuild leaves them: each carries a `devcontainer.persist` label naming
  what it holds. Left behind with no container, they are removed the way the
  orphaned Claude state volume is, and one whose label says it belongs to
  something else is refused like any other.
- A volume the container mounts under `.vscode-server` that carries no
  `devcontainer.persist` label is the shared pair a container built before
  per-profile volumes mounted, and a container of another profile may still
  mount it, so a clean and a rebuild keep it and name it among the volumes they
  kept. `docker volume rm` removes it once no container mounts it.
- A volume whose `devcontainer.persist` label is not the one expected is never
  removed for the profile, and no override changes that. A workspace volume
  carries none and the Claude state volume carries `claude`; a volume that says
  otherwise belongs to something else, and the message names the
  `docker volume rm` that removes it if it is yours.
- A volume with the name of the Claude state volume that lacks the label is
  refused by a build before it is kept, and by a clean or a rebuild before
  anything is removed, whatever any override says. A rebuild asks the same
  while a
  container exists, and also refuses one that carries another label. The one it
  takes instead is the volume the container itself mounts with no label, which
  the build makes again with the label.

## Git credentials

Git in the container reaches a git host by two routes. The first is VS Code's
own forwarding, which works only while a window is attached. The second is the
credentials a push writes into the container (`make push-creds
PROFILE=<name>`), which work whether a window is attached or not. Both carry
every account you hold on the host, so a personal account and a work account
that alone can read the work organizations both work in the container.

### VS Code's forwarding, while a window is attached

The Dev Containers extension does not copy any secret into the container. It
forwards each git credential request to this machine:

- When a window attaches, it copies `~/.gitconfig` into the container if the
  container has none (`dev.containers.copyGitConfig`, on by default). It then
  runs `git config --replace-all credential.helper` in `/etc/gitconfig` and
  `~/.gitconfig` to install its own helper, a small node script.
- That helper sends git's request (protocol, host, path, username) over a Unix
  socket named by `REMOTE_CONTAINERS_IPC` to the extension. The extension runs
  `git credential fill` (or `approve`, `reject`) on this machine and returns the
  answer. Whatever helper this machine uses answers it: Git Credential Manager,
  the macOS keychain helper, or gh.
- `REMOTE_CONTAINERS_IPC` is set only in processes VS Code starts. The socket
  works only while a window is attached. A `docker exec` from this machine, or a
  process still running after the window closed, has no working socket, and the
  helper fails.
- The same channel forwards the ssh agent (`SSH_AUTH_SOCK`, a
  `/tmp/vscode-ssh-auth-*.sock`) and the gpg agent.
  `dev.containers.githubCLILoginWithToken`, off by default, would also log `gh`
  in with this machine's token.

### What a push writes, for every account

The container holds no credential of its own until one is pushed to it.

- postCreate sets `credential.helper store` and the SSH→HTTPS URL rewrite in
  `~/.gitconfig`.
- Pushing is `make push-creds PROFILE=<name>`'s job, a profile's push
  ([Pushing a profile](profiles.md#pushing-a-profile)). `make build
  PROFILE=<name>` runs it as its last step and `make up PROFILE=<name>` runs it
  when the container already exists.
- The git half is `devcontainer_config.gitcreds`. It asks this machine's helper,
  through `git credential fill`, for each account the profile names, by name:
  the default account and the account each organization routes to. This
  machine's own `credential.*` settings are never read.
- It writes one line per account to `~/.git-credentials` (mode 600) and
  nothing else. The username rules and `credential.helper store` in
  `~/.config/git/config` are written by [the profile
  push](profiles.md#pushing-a-profile).
- `~/.config/git/config`, not `~/.gitconfig`, because the extension rewrites
  `credential.helper` in `~/.gitconfig` on every attach. Git reads
  `~/.config/git/config` as part of the global scope, after `/etc/gitconfig` and
  before `~/.gitconfig`, and the extension leaves it alone.
- The push proves the result before reporting success: `git credential fill`
  for every stored account with `REMOTE_CONTAINERS_IPC` removed, which is how a
  detached process sees git.
- `make verify-container PROFILE=<name>` repeats that check on demand, on either
  engine, with the rest of what the profile declares.
- A remote engine's first clone asks this machine for the credential by the
  whole origin URL, so the username rule for origin's organization picks the
  account.

### How the two fit together

The container ends with the extension's helper first and `store` after it. While
a window is attached, the extension's helper answers, and git hands the answer
to `store` as well, which keeps `~/.git-credentials` current. With no window
attached, the extension's helper has nothing to forward to, and `store` answers
with the right account for each organization, because the username rules travel
with it.

- Window attached
  - Personal repository: the extension forwards to this machine
  - Work organization repository: the extension forwards to this machine
- No window attached (an agent, a `docker exec`)
  - Personal repository: `store`
  - Work organization repository: `store`, through the org's username rule
- Window reattached (it rewrites `~/.gitconfig`)
  - Personal repository: both of the above, unchanged
  - Work organization repository: both of the above, unchanged
- Container restarted
  - Personal repository: `store`
  - Work organization repository: `store`
- Container rebuilt
  - Personal repository: the build pushes again
  - Work organization repository: the build pushes again

A credential that is revoked or rotated on this machine stays stale in the
container until `make push-creds PROFILE=<name>` runs again, or until an
attached window refreshes it through git's own `approve` step.

## Git hooks

`make hooks-install` installs a pre-commit and a pre-push hook, both written by
`gd_kit.githooks`, so hook content has exactly one source instead of being
duplicated between the two `.git/hooks/*` files. The command behind it is in
[the kit page](gd-kit.md#commands).

- **pre-commit** execs `make hooks-run`, which is `make lint`: private files
  untracked, no nested repos, JSON parses, shellcheck over every tracked shell
  script, ruff over the Python (lint rules and formatting), mypy in strict
  mode over every tracked Python file, bandit over every tracked Python file,
  actionlint over the workflows, markdown, US English spelling, no
  em or en dash in any tracked file, and a secrets scan of whatever is
  currently staged.
- **pre-push** execs `make hooks-run-push`, which runs `lint`, then scans every
  commit in the pushed range, not just the tip, then runs `make test` and
  `make coverage` over the whole suite. CI runs the suite as slices of
  `make coverage`, joined by `make coverage-combine` (see the slices in
  [environment-setup.md](environment-setup.md)). A step that fails stops the
  push before the slower ones run.
  - Git hands the hook one `<local ref> <local sha> <remote ref> <remote sha>`
    line per ref being pushed on stdin.
  - `gd_kit.githooks.ranges_from_push_refs` turns that into one `<a>..<b>` range
    per ref: an all-zero remote id (a branch the remote has never seen) becomes
    every commit reachable from the local tip that is not already reachable from
    a remote-tracking ref this checkout knows about, so a branch forked from
    `main` scans only its own new commits, not `main`'s history too; an all-zero
    local id (a delete) contributes nothing to scan.
  - Each range is scanned with the same detectors staged mode uses, over each
    commit's added lines and its message, since the squash commit that lands on
    the default branch carries the pull request title.
  - The whole range is scanned, not just the tip, because a credential
    introduced early and removed later still reaches the remote in history the
    moment the commit that added it is pushed; scanning only the tip would miss
    it.

Every linter runs with its rules intact.

- No rule is disabled and no severity floor narrows a tool. Each tool is handed
  every tracked file it covers, and mypy runs over every tracked Python file.
  The one rule that does not run everywhere is pytest's assertion, B101: the
  `assert_used` plugin's own skips configuration scopes it to the tests tree,
  the operator's decision on [issue
  #66](https://github.com/matthew-dresden/general-dev/issues/66). A finding is
  fixed in the code or the document and never hidden.
- The only skips are bandit's two, both the launcher's own: `gd_kit.launch` is
  the one module that starts a process, and the skips cover its import and its
  two calls.
- Markdown is checked at `pymarkdownlnt`'s default rules, so a line is at most
  80 columns, a heading is a heading and not bold text, no heading text repeats
  within a document, and there is no inline HTML.
- `tests/test_lint_rules_intact.py` pins this: it fails when a config disables,
  ignores or loosens a rule, when a tool is handed fewer files than git tracks,
  and when a seeded long line, bold heading, inline HTML or em dash, or a type
  error in each kind of tracked Python file (a test, a script, a hook, a
  provider script and both packages), does not make `make lint` fail.

Installing is idempotent: a second `make hooks-install` leaves the hooks
byte-identical, and it refuses to overwrite a hook it did not write, in case a
developer already has their own pre-commit or pre-push hook. A hook counts as
written by it when it carries the kit's marker line, or the earlier marker line
`make hooks-install` passes to the kit (see [the kit
page](gd-kit.md#how-this-repository-consumes-it)); a hook with the earlier line
is upgraded.

To check for drift, whether an installed hook still matches what
`make hooks-install` would write, without rewriting it, run:

```sh
make hooks-check
```

It runs the one implementation of the check, with the install target
`make hooks-install` names, and prints a `match` or `drift` line for each hook.
The module command, `python3 -m gd_kit.githooks check`, exits 1 when any hook
has drifted or is not installed, and [the commands section of the kit
page](gd-kit.md#commands) says what a make target does with that code.

Git runs the hooks of `core.hooksPath` instead of `.git/hooks` when that setting
is set, and the hooks installed in `.git/hooks` then run only if the hooks of
that directory run them. `make hooks-install` and `make hooks-check` print one
note naming that directory when git runs a directory other than `.git/hooks`,
and change no exit status; [the commands section of the kit
page](gd-kit.md#commands) has what the note says.

- `make hooks-uninstall` removes both hooks.
- Running that command (or any of the other patterns the Bypass denial section
  below lists) through Claude Code's `Bash` tool is itself a denied bypass.

The workspace is cloned into a volume on every engine, from this checkout or
from origin at a pinned ref, so the container has its own `.git` directory, one
`make hooks-install` on the host never touches.

- Without a second install, a commit made from a container terminal, where most
  work in this repository happens, would run no secret scan at all, the
  unguarded path becoming the common one instead of the exception.
- postCreate closes that gap: after the workspace and its `.git` directory are
  in place, it runs the identical `make hooks-install` the host uses, so the
  container renders the same hook content from the same `gd_kit.githooks` module
  rather than a second copy.
- A failed install aborts postCreate rather than continuing with no hooks in
  place: a container that reached the prompt with no guard would run
  `git commit` with no secret scan, at the moment a developer is least likely to
  be reading the setup log.

## Bypass denial

The threat this control answers is not a secret reaching the repository, but an
agent or a human disabling the controls above under time pressure.

- The hook contract ("Bypass denial") fixes the denied surface.
- A `PreToolUse` hook on the `Bash` matcher, `.claude/hooks/deny_bypass.py`,
  registered in `.claude/settings.json`, denies every structurally recognized
  attempt made through Claude Code's `Bash` tool to run one of the following,
  naming the rule and the fix instead of only refusing.
- This hook intercepts only commands issued through that tool.
- A command a human (or an agent working outside Claude Code) types directly
  into a host or container terminal is not intercepted here at all, and stays
  covered, if at all, only by the git hooks the previous section describes.

The denied patterns:

- `git commit --no-verify`, its `-n` alias (bare or bundled with another short
  option, for example `-vn`), and `git commit --no-gpg-sign`.
- `git push --no-verify`.
- Any `HUSKY=`, `SKIP=` or `PRE_COMMIT_ALLOW_NO_CONFIG=` assignment, whatever
  the value, whether written inline before the program or behind `env`, wherever
  in a chained command they appear.
- `git add -f` / `--force` of a path `.gitignore` excludes.
- `rm` or `chmod` targeting anything under `.git/hooks`.
- `make hooks-uninstall`, including the `make -C <dir> hooks-uninstall`
  spelling.

Evaluation is structural: a command line chained with `&&`, `||`, `;`, a pipe, a
bare `&` background operator, simply a newline (the ordinary shape of a
multi-line Bash-tool command), or a statement wrapped in a subshell `( )` or a
brace group `{ }`, is denied when any segment matches, not only the first.

- A denial is decided from the tokenized program, arguments and leading
  assignments, never a substring search over the raw text.
- The program name is compared by its basename, so
  `/usr/bin/git commit --no-verify` and `/bin/rm .git/hooks/pre-commit` are
  denied the same as the unprefixed spellings.
- A bare-word launcher ahead of the program (`sudo`, `env`, `command`, `nohup`,
  `time`, `doas`, `nice`, `ionice`, `setsid`, any number of them chained) and a
  shell reserved word that would otherwise be misread as the program after a `;`
  inside a compound statement (`then`, `else`, `elif`, `do`, `done`, `fi`,
  `while`, `until`, `case`, `esac`, `in`, `function`, `if`, `!`) are both walked
  past the same way, so `sudo git commit --no-verify` and
  `if true; then git commit --no-verify; fi` deny exactly as the unprefixed,
  unwrapped spelling does.

Known limitations, so this section does not claim broader coverage than the hook
delivers:

- A denied command nested inside a quoted string this hook cannot re-parse
  (`bash -c "<command>"`, `sh -c "<command>"` and `eval "<command>"`) is not
  recovered from that string.
- A `git -c core.hooksPath=<path>` global config assignment is walked past
  without its value being inspected.
- A launcher combined with its own flags (`sudo -u root`, `env -i`,
  `nice -n 10`) is not walked past, only the bare word is.
- A wrapper that requires a positional argument before the command it runs
  (`timeout <n>`, `stdbuf <opts>`, `xargs`) is not treated as a launcher at all.
- Each of these is documented here, in the module docstring, as a hardening
  candidate for a follow-up unit, not asserted as covered.

- `git push --dry-run` is permitted: under `push`, `-n` means dry run, a
  rehearsal that changes nothing, not the `commit` alias for `--no-verify`.
- The same two characters are read in the context of the subcommand they follow
  rather than matched blindly, so `git commit -n` is denied while `git push -n`
  is not.

The default is deny for anything the hook cannot understand: an untokenizable
command line, an event on stdin that is not valid JSON or carries no command, or
a `git add -f` whose ignore check cannot run, all deny rather than allow. The
ignore check starts the `git` it finds on `PATH` by its absolute path, looked up
when the first path needs checking and once for the invocation, so a command
that checks no path looks nothing up. A `git` that is not on `PATH` is an ignore
check that cannot run: the call is denied, with exit code 2 and a message that
names `git` and says it was not found on `PATH`.

A denial that looks wrong is not worked around with a different spelling of the
same bypass.

- Fix the underlying problem the flag was reaching for (a genuinely broken hook,
  a signing key that needs configuring), or escalate to a human operator, who
  can evaluate whether the denied action is legitimate.
- Only a human, not this hook and not the agent it stopped, approves running a
  command it lists above.

## Creating the container

`make build PROFILE=<name>` builds the container the same way on every engine,
local or remote, and `make rebuild PROFILE=<name>` is `make clean
PROFILE=<name>` followed by it. It runs, in this order:

1. The checks, which come before anything is made or removed, so a build that
   refuses leaves nothing behind and a rebuild that refuses destroys nothing
   ([Guarding unpushed work](#guarding-unpushed-work) says what each override
   skips).
   - The profile must be saved (a profile folder with uncommitted changes or
     unpushed commits is refused, as
     [profiles.md](profiles.md#selecting-a-profile) says).
   - The tools must be installed: git, python3, `tee`, `mkfifo`, `mktemp` and
     `awk`, which relay the CLI's output and read it for the Python feature's
     warning, and the devcontainer CLI, which `make devcontainer-cli` installs.
   - A remote engine also needs the branch on origin and no unpushed commits.
   - `.devcontainer` must be committed. The refusal lists each path with git's
     mark for it and offers three ways on. A path marked `??` is not tracked,
     and one that you did not write and that no current release makes, such as a
     file an earlier release made, is read by nothing, so delete it. A change
     made on purpose is committed. `ALLOW_UNSAVED=1` builds with the files as
     they are.
   - `shell.env` must be readable, on every engine that seeds it: the local, SSH
     and EC2 engines. The azure and gcp engines bootstrap it from their store.
   - A remote engine also needs an `origin` remote and this machine's credential
     for it.
   - A profile that sets a `tool_ref` is built from that ref and not from this
     checkout, which changes three of the checks above and adds one
     ([A pinned `tool_ref`](#a-pinned-tool_ref)).
2. Then the container and the volumes: no container of that profile may already
   exist on the engine, and no workspace volume of that name may be left
   ([a volume with no container](#a-volume-with-no-container) says what a build
   refuses and what clears it).
3. The override config, generated by
   `python3 -m devcontainer_config.cli profile-override`, which reads the
   resolved `devcontainer.json` on standard input and prints the override. The
   configuration is read from this checkout's `.devcontainer`, or from the export
   of the profile's `tool_ref`. That output echoes `devcontainer.json`, so the
   command refuses it with one error, and no stack trace, when it nests past
   [the limit on nesting](profiles.md#schema-reference).
4. On an azure or gcp engine, `shell.env` is published to the engine's store
   when this machine's copy is newer than the published one, so the container
   bootstraps from the file as it is now. The SSH and EC2 engines have no store:
   their container reads the copy the build seeds.
5. The volume `general-dev-<name>-claude`, which holds Claude's state. It is
   created with the label `devcontainer.persist=claude` when it does not exist,
   handed to `vscode` on every build, and kept when it does exist. It is made
   before the workspace volume, so a failure to prepare it leaves nothing that
   the retry is refused for. The profile's two VS Code volumes are made the same
   way beside it, each with the label naming what it holds, and they need no
   chown: the image owns the directories they mount, and docker fills an empty
   volume from it when the container is created.
6. The seed of the workspace volume `general-dev-<name>`, from the cached base
   image, then handed to the container's uid. The volume this build made is
   removed when the run ends before a container exists for the profile, whether
   the seed failed, `devcontainer up` failed or the run was interrupted, so a
   retry is not refused for it, and the run says that it was removed. When a
   container of the profile exists, the volume is kept, since docker does not
   remove a volume a container mounts, and the run names
   `make rebuild PROFILE=<name>`, which replaces both. A build refused for its
   Python interpreter, or one whose CLI failed with the feature's warning in its
   log, names `make rebuild-no-cache PROFILE=<name>` instead
   ([the refusal](#a-build-refuses-an-interpreter-the-feature-did-not-verify)).
   When the engine cannot say whether a container exists, the volume is left as
   it is and the run says so, naming `make rebuild PROFILE=<name>` for a
   container that exists and `make rebuild PROFILE=<name> ALLOW_UNPUSHED=1` for
   none, which a plain rebuild refuses. When the removal itself fails, the run names
   the `docker volume rm` that removes the volume. A volume that is there when
   the build goes to create it is refused and never removed.
   - The local engine clones this checkout, unless the profile pins a
     `tool_ref`. The seed container mounts the checkout read-only. The clone
     holds the checked-out branch, so a commit that is reachable from the
     checked-out branch is in the container whether or not it is pushed. The
     other local branches of this checkout are not carried: a branch that is
     only on this Mac is not in the container.
   - The clone names the real origin, and its remote-tracking refs are the ones
     this checkout last knew of it, not this checkout's branches, so a commit
     that is not pushed still shows as not pushed from inside the container.
   - The checked-out branch has the upstream this checkout gives it when that
     upstream is on origin and the clone holds its remote-tracking ref, and no
     upstream in every other case. A branch that was never pushed therefore
     reads as "has no upstream" in the guard, and never as an upstream that no
     longer exists.
   - `shell.env` is not tracked, so a clone does not carry it. The local and SSH
     engines write the file into the volume as it is, over the seed container's
     standard input, so no value is on a command line. An SSH or EC2 engine is
     given the transformed `shell.env` the store kinds publish, since neither
     holds a store.
   - Nothing else untracked comes with the clone, so a container sees no
     untracked file of this checkout.
   - A remote engine cannot read this checkout, so it clones **origin**, with
     this machine's git credential on the seed container's standard input. The
     azure and gcp engines bootstrap `shell.env` from their store at
     postCreate; the EC2 engine's container reads the copy its build seeds.
   - Every build that clones origin asks this machine's git credential helper
     for the credential of origin with its checks, before it makes or removes
     anything, so that a credential that is missing is refused here and not on
     the engine, and asks again when it seeds the clone. A rebuild asks with its
     own checks, then tears the container down, and the build it runs asks
     twice more. Each ask is bounded by `CREDENTIAL_HELPER_TIMEOUT` seconds
     ([How shell.env and the git credential
     travel](environment-files.md#how-shellenv-and-the-git-credential-travel)
     gives the default), under the `timeout` command, and the helper is told
     never to prompt (`GIT_TERMINAL_PROMPT=0` and `GCM_INTERACTIVE=false`). A
     helper that does not answer in time fails the run with a message that
     names the host and the variable, says to store a credential for the host
     (`gh auth login` does that for a host that `gh` serves) or to allow the
     helper longer, and names the command that ran. It prints no part of the
     URL, and none of what the helper had printed. A call that ends
     with a status above 124 other than 128, which is the `timeout` command
     failing or a signal ending the call, is refused as no answer too, and a
     helper that exits with any other failure holds nothing, which is the
     refusal `no git credentials`. The `timeout` command is looked for with
     the other tools, so a machine that has neither `timeout` nor `gtimeout` is
     refused before origin is read. A value of the variable that is not a whole
     number of seconds is refused by name before anything is made, by the rule
     [the pinned `tool_ref` section](#a-pinned-tool_ref) gives for
     `TOOL_RESOLVE_TIMEOUT`. Each ask can wait as long as the variable, so a
     helper that answers one ask and then waits ends the run at a later one,
     which is after the Claude state volume was made and before the workspace
     volume is for a build, and after the teardown for the last two asks of a
     rebuild. The `timeout` command ends the call with `TERM` and sends no
     `KILL`. git ends on `TERM` whatever its helper does, so a helper that
     ignores `TERM` does not hold the build, but it keeps running as an orphan
     until its own wait ends. That was checked with git 2.50.1 and GNU timeout
     9.12 on macOS.
   - The bound starts at those asks and at the resolver's call, and not before
     them. A remote build of a profile that pins nothing first runs
     `git fetch origin <branch>` to check that the branch is on origin, and that
     fetch has no limit and none of the no-prompt settings, so a helper that
     waits for a person there holds the build.
   - A profile that pins a `tool_ref` clones **origin** at that ref on every
     engine, the local one included ([A pinned
     `tool_ref`](#a-pinned-tool_ref)).
7. `devcontainer up --override-config …`, which blocks through the image build
   and postCreate and ends the build with its exit code, except that an image
   whose Python interpreter the feature did not verify is refused
   ([the refusal](#a-build-refuses-an-interpreter-the-feature-did-not-verify)).
8. The profile push step, which is last.

A rebuild runs the checks, the override config, the store check and [the label
check of the Claude state volume](#a-volume-with-no-container) first, so nothing
is removed for a build that could not start. Then it tears the
container down, which [One container for each
profile](#one-container-for-each-profile) describes, and runs the build above
from the top. The teardown lists the volumes it removed and the ones it kept.

What the override holds:

- `workspaceMount` points at the workspace volume, with `workspaceFolder`
  `/workspaces/general-dev`, and a mount of the claude volume at
  `/home/vscode/.claude-state`, which is also the value of `CLAUDE_CONFIG_DIR`
  (`devcontainer_config.repo.CLAUDE_STATE_DIR`, one constant for both).
- `updateRemoteUserUID` is `false`, so `vscode` keeps the uid its image gives it
  on every host. The build hands the workspace volume and the Claude volume to
  that uid (`CONTAINER_UID_GID`), and they are volumes the build owns and not
  binds of the host's files, so the host's uid must not matter. Left at its
  default, the Dev Containers CLI changes the uid of `vscode` to the host
  user's on a Linux host (it skips that step on macOS), and `vscode` then owns
  none of the seeded files, which the seed leaves readable by their owner
  alone.
- `runArgs` carries `--name general-dev-<name>` and the labels
  `devcontainer.project`, `devcontainer.profile` and `devcontainer.profile.ref`.
  A profile that declares `extensions` or a `postAttachCommand` is also stamped
  with `devcontainer.profile.extensions` or
  `devcontainer.profile.postAttachCommand`, so `docker inspect` answers what
  the profile declared; a profile that declares neither carries neither, and a
  rebuild after a field was removed stamps none. Both reach the container when
  it is created, so a change to either is a rebuild, like a bundle.
  The `mounts` are the base's with any mount at the two VS Code targets
  replaced, then the Claude volume and the profile's own two VS Code volumes,
  one mount per target: the Dev Containers CLI resolves two mounts of one
  target to the last of them and says nothing, so the override refuses a
  duplicate instead of relying on the order
  ([Definition](#definition) says what each volume holds).
- `containerEnv` carries what the engine's kind adds: for azure
  `DEVCONTAINER_ENGINE_KIND` and `DEVCONTAINER_VAULT_NAME`, and for gcp
  `DEVCONTAINER_ENGINE_KIND`, `DEVCONTAINER_GCP_PROJECT` and
  `DEVCONTAINER_SECRETS_PREFIX`. The local, SSH and EC2 engines add nothing:
  no store prefix reaches any container.
- `features` is the core of the base configuration, whose Python feature
  installs the pipx tools of the profile's bundles, and the features of each of
  those [`bundles`](profiles.md#bundles). `customizations` is the base's, with
  the extensions and the settings of the bundles merged into `vscode`
  ([Definition](#definition) says the rules). The CLI reads the override in
  place of `devcontainer.json` and does not merge the two, so a bundle the
  profile leaves out is not installed. A `postAttachCommand` the profile
  declares is composed after the definition's own
  ([the definition](#definition) says the order). `containerEnv` also records the
  selection, as
  `DEVCONTAINER_BUNDLES` (the bundles, comma separated) and
  `DEVCONTAINER_TOOL_REF` (the `tool_ref`, empty when there is none), on every
  build. A container built before bundles were recorded, which is one of any
  release before 2.0.0, has neither variable, so it is told from one built with
  no bundles ([A container built before bundles were
  recorded](environment-setup.md#a-container-built-before-bundles-were-recorded)).
- The committed file is untouched. The override is written to a temp file, and
  the CLI resolves a config's relative paths against the config it was handed,
  so `build.dockerfile` and `build.context` are rewritten absolute against
  `.devcontainer` on the way through. Without that the build would look for the
  Dockerfile next to the temp file.

The project name is pinned to `general-dev` on every engine and cannot be
changed from the environment.

The config is read from this machine while the checkout comes from commits, so
the build refuses to run when `.devcontainer` has uncommitted changes, otherwise
the container would not contain the config that built it. A profile that pins a
`tool_ref` reads the config from the export of that ref, so it has no such
refusal.

The build ends at the profile push step, which puts the profile's credentials
in the container (see the Secrets model section below) and ends with the push's
closing line, `the profile is in the container` unless an entry waits for a
rebuild ([Entries that need a rebuild](profiles.md#entries-that-need-a-rebuild)).
A credential that fails to resolve fails that step, so the build exits non-zero
with the container up and the profile not in it.

- Fix the credential (`make creds-init PROFILE=<name>` stores what is missing),
  and run `make push-creds PROFILE=<name>`; no rebuild is needed.
- `make verify-container PROFILE=<name>` re-checks the pushed state inside the
  container at any time, on either engine.

The image carries no asdf: Python and Node come from devcontainer features, and
nothing else references asdf. A project that wants it must add that support
deliberately.

### A pinned `tool_ref`

A profile that sets [`tool_ref`](profiles.md#tool_ref) is built from the
`.devcontainer` folder of that git ref on origin, and not from this checkout.
[ADR 0004](adr/0004-bundles-and-tool-ref.md) records why. The Makefile,
`container.sh` and kit code that run are still this checkout's, and the build
above changes as the list below says.

A pinned ref is trusted exactly as this checkout's own `.devcontainer/` is, and
that includes the host-side keys of its `devcontainer.json`. The override is the
whole resolved configuration of the ref, so `initializeCommand` runs on this
machine as this user, and `runArgs` and `mounts` reach the engine. `tool_ref`
therefore controls what the container is built from, and not only what goes
into it, and a profile that names a ref names something trusted with this
machine. The decision record says why those keys are not refused.

- The build asks the resolver, `python3 -m devcontainer_config.cli
  tool-resolve`, for the ref once per run, with origin on its standard input.
  The call is among the checks, so a build that cannot resolve the ref makes
  nothing, and a rebuild asks before it removes anything and so destroys nothing.
  A refusal ends the run with exit code 1 and the resolver's own message. The
  resolver refuses a ref that origin holds neither as a tag nor as a branch, a
  commit that no branch or tag of origin reaches, and a name that is both a tag
  and a branch on origin, since a profile cannot say which one it means.
  [The tool cache](environment-files.md#the-tool-cache) says where the resolver
  keeps the export, which is the folder the build reads, and how it keeps it
  intact.
- `TOOL_RESOLVE_TIMEOUT`, in seconds, is set in
  `.devcontainer/remote-docker/config.env` and bounds that call. A call that is
  not finished by then ends the run and the message names the setting. The
  value is a whole number of seconds of 1 or more, written as digits with no
  unit and no leading zero, at most 8 digits, and any other value (`0`, `010`,
  `10s`, `1.5`, `100000000`) is refused before the resolver runs, since a `0`
  is no limit to the `timeout` command, and neither is a number of seconds that
  it cannot count, which a number of many digits can be: GNU timeout 9.12 on
  macOS warns and sets no limit for 100000001, and that is the one system it
  was measured on. `CREDENTIAL_HELPER_TIMEOUT` follows the same rule. The
  bound is `timeout`, or
  `gtimeout` where coreutils installs that name (`brew install coreutils` on
  macOS), and a machine with neither is refused with the install command, which
  names the call that needed it. A build, a rebuild, an `up` and a reopen of a
  profile that sets `tool_ref` all make the call, so all four need it. A
  resolver that ends with a status above 124, which is the `timeout` command
  failing or a signal ending it, is refused with that status named and not
  passed on bare. Each of those refusals names the command that ran, so a run of
  `up` is told `make up PROFILE=<name>` and never `make build PROFILE=<name>`.
  Git is told not to prompt, so a credential that origin asks for and this
  machine does not give is a refusal and not a wait.
- The origin of this checkout must be an `https` URL, because the credential
  the seed writes for the clone is an https one and a clone of any other kind
  of address finds none. An `http` URL, an ssh URL, an scp-like address, a `git`
  or `file` URL and a local path are refused before anything is made. The
  message names the kind of address and not the address, and gives the
  `git remote set-url origin https://<host>/<owner>/<repo>.git` that fixes it.
- A password in the URL of origin is refused by every command that reads origin:
  a build and a rebuild, pinned or not, on every engine, a reopen of a pinned
  profile (and so the end of `up`), and every command that names the docker
  context of an instance, which takes the name of the repository from origin
  with the same rule. That name is the last segment of the path of the URL, so
  an origin with no path is refused too, and its host is never the name. The
  refusal ends the run with exit
  code 1 before the resolver is asked and before any volume is made, and it
  gives the `git remote set-url origin` above and no part of the URL. It also
  says that a `url.<base>.insteadOf` rule of a git config file can add a
  password to a URL that has none, since git applies those rules to origin, and
  gives `git config --show-origin --get-regexp '^url\..*\.insteadof$'`, which
  lists the rules and the file of each. The
  authority of a URL is what stands between its `://` and the first `/`, `?` or
  `#`, which is where git ends it, and the shell and the resolver read it the
  same way, so a user-info written after a `?` or a `#` is part of the query,
  and the host is the one before it. The password is the text after the first
  `:` of the user-info, so `https://<user>:@<host>/...` has none, and an
  scp-like address has no password syntax. A URL that starts with `-` is
  refused before anything else of it is read, since git reads it as an option
  and not as an address, and `--upload-pack=<command>` is an option that runs a
  command; the message says to write a URL or a path that does not start with
  `-`. Every character of the URL is a
  printable ASCII one, `!` to `~`, so white space, a control character and a
  character outside ASCII, an accented letter included, are refused anywhere in
  it, whatever the locale: git keeps what it is given as written, a line break
  would be read as a second key of what the credential helper is asked, and a
  shell cannot tell what is white space or printable outside ASCII the same way
  in every locale. Any other byte is written percent-encoded, and the shell and
  the resolver refuse the same set. A port that is not made of digits is
  refused too, which is what a password that holds an unencoded `/`, `?` or `#`
  leaves: no password goes in the URL, and those characters of a user name are
  written percent-encoded. An address with no scheme and a `:` before its first
  `@` (`<user>:<password>@<host>:<path>`), or before its first `@[`
  (`x@<user>:<password>@[::1]:<path>`), is refused as well. git reads an address
  with no scheme as a host and a path on it, and the host ends at the first `:`
  after the `]` of the first `@[` when the address has one, and at its first `:`
  otherwise. With a stand-in `ssh`, git connects to the host `<user>` for
  `<user>:<password>@<host>:<path>` and asks it for the path
  `<password>@<host>:<path>`, and it connects to the host `::1` with the login
  `x@<user>:<password>` for the second, so a password written that way travels
  in a path to a host that was never meant, or in a login. The text before the
  first `@[`, or before the first `@` when there is no `@[`, up to its first
  `/`, is what is read, because an address with a `/` before its first `:` is a
  path of this machine and no host is contacted. An address such as
  `<host>:<dir>/a@b`, which is a path on a host that holds an `@`, has a `:`
  before its `@` too, and the rule cannot tell it from the first, so it is
  refused: write it as `ssh://<host>/<dir>/a@b`. The message names the problem
  and the fix and prints no part of the address. An scp-like address with no `:`
  before its `@`, `git@<host>:<owner>/<repo>.git`, is not refused by this rule.
  An address with no scheme is refused too when a `:` comes before any `/` of
  it and an `@` stands between a `[` and the next `]`
  (`x@[<user>:<password>@<host>]:<path>`, `[x@<user>:<password>@<host>]:<path>`
  and `[x@<user>:<password>@::1]:<path>`). git ends a host that starts with
  `[`, at the start of the address or after the first `@` that has a `[` right
  behind it, after its `]`, and gives ssh what stood between the brackets as
  the host argument, with the brackets off and whatever stood before that `@`
  in front of it. With a stand-in `ssh`, the first two reach it as the host
  `x@<user>:<password>@<host>` and the third as `x@<user>:<password>@::1`, a
  login that carries the password, and `x[]@[<user>:<password>@<host>]:<path>`
  reaches it as `x[]@<user>:<password>@<host>`, so every `[` is read, wherever
  it stands. That message has its own heading, since
  `[x@<host>]:<path>` holds no password, and it too names the fix and prints no
  part of the address. A host in brackets is an IPv6 literal and holds no `@`,
  so `git@[::1]:<path>`, `<user>@[fe80::1]:<path>`, `[::1]:<path>`,
  `a@[b]:c@d` (an `@` after the brackets), an address with a `[` that no `]`
  follows and a path of this machine such as `/srv/[a@b]/repo.git` are not
  refused. `<host>:<dir>/[a@b]`, a path on a host that holds an `@` between
  brackets, is, and the rule cannot tell it from the others: write it as
  `ssh://<host>/<dir>/[a@b]`. The credential that
  the seed stores is for the host and the port that the authority names. A user
  name alone (`https://<user>@<host>/...`) is allowed:
  this machine's credential helper answers for that account, so it has to be
  able to supply that account's password, and git is given the name in a private
  file and not in the URL. A token never belongs in the URL, as the user name or
  as a password: a token written as the user name cannot be told from an account
  name, and it fails at authentication. A token can also be written in the
  query string or the fragment of the URL, so every message shows the URL as its
  scheme, its host and port, and its path, and nothing else, and that holds for
  a remote build that pins nothing too. An address with no scheme, a path of
  this machine or an scp-like `<user>@<host>:<path>`, is printed as it was
  written, since git reads a `?` or a `#` in it as part of the path and the
  rules above leave it no place for a password. `//<user>:<secret>@h.invalid/x`
  and `/srv/<user>:<secret>@h.invalid/x` are local paths to git, so
  `tool-resolve` prints them whole, and `git@<host>:<path>?token=<secret>` also
  prints its token. A token never belongs in an address of that kind
  either. What git is given is the
  address as it was written without the user-info of an http or https URL, so a
  query string still reaches the host that asked for it, and the line git prints
  when it cannot reach a host names that address. The resolver takes the user
  name, the query string and the fragment out of that line. The seed prints what
  its clone says with every copy of the address git was given replaced by the
  address a message shows, so the lines of git and its exit status are kept and
  none of them holds a query string or a fragment. A `:` after the user name
  with nothing after it is no
  password, and git reads it as an empty one and asks no credential helper, so
  the build ends with `no git credentials`, which says to take that `:` out of
  the URL.
- `DEV=1`, given on the command line or inherited from the environment, is
  passed to the resolver as `--dev`, and any other value is not. [The profile
  reference](profiles.md#tool_ref) says which refs it lets through. A ref that
  does not contain `devcontainer--v2.0.0`, the oldest release this tool builds
  from, is refused either way, and so is an origin that holds no tag of that
  name (`origin has no tag devcontainer--v2.0.0`), since nothing can be judged
  without it. An inherited `DEV=1` widens the gate for every build of that
  shell, so unset it unless you mean it. The refusal of a branch, a commit or a
  tag that is not a release says to run the same command with `DEV=1`, and a
  profile that was built with `DEV=1` needs `DEV=1` on every later `up` and
  `reopen`, since each resolves the ref again.
- `devcontainer read-configuration`, the `CONFIG_DIR` of the override and
  `devcontainer up --workspace-folder` all name the folder of the export, so the
  image is built from the files of the ref. The build honors the lockfile the
  exported ref carries, the way any build does: it hands the CLI a copy of the
  export's configuration with the subset of the export's own
  `devcontainer-lock.json` beside it, and passes `--frozen-lockfile`. A ref
  released before the lockfile existed carries none, and its build passes
  `--no-lockfile` instead, so the CLI writes no `devcontainer-lock.json` into
  the export, and the resolver refuses an export that holds one as changed.
- The `reopen` target, and the end of `up` that calls it, read the workspace
  folder of the window from that configuration too, so they ask the resolver
  once per run as a build does, and the window opens on the `workspaceFolder` of
  the export. A refusal stops the run before the VS Code server is seeded and
  opens no window, and `up` asks the resolver before it starts a container that
  exists or pushes the profile into it, so a refusal leaves both undone. The
  call needs origin to answer, and git, python3 and
  `timeout` or `gtimeout`. No run reads the configuration of a pinned profile
  before the resolver has answered: the script refuses to, and never reads this
  checkout in its place.
- The two checks that are about this checkout's `.devcontainer` are skipped,
  since the build reads the export of the ref and clones origin at it: it need
  not be committed, and the branch need not be on origin with nothing unpushed,
  on a remote engine. A profile that pins nothing keeps both.
- The seed clones origin at the ref on every engine, the local one included.
  A tag or a branch is cloned with `git clone --branch <ref>`, and a commit is
  cloned by no name. Each is then detached at the commit the resolver found, so
  a tag that was moved, or a branch that was pushed to or was made with the
  name of the tag, between the resolver's answer and the clone fails the seed
  and never leaves a volume that holds other tooling than the build read. The
  credential is this machine's, on the seed container's standard input, so a
  pinned build needs an `origin` remote and a credential for it on the local
  engine too.

## A shell or one command in the container

`make exec PROFILE=<name>` acts on the running container the profile names, on
the engine the profile names, as the container user. It has two forms.

- A shell: `make exec PROFILE=<name>` opens `CONTAINER_SHELL`, which is
  `/bin/zsh` unless set otherwise, and needs a terminal on standard input.
  - Without one, as in a script, a CI step or an agent, it stops with status 1
    and one line that says standard input is not a terminal and names the way
    on: run it from a terminal, or use the command form. Another shell does not
    help, and the line does not suggest one.
  - A shell that cannot be started in a terminal ends with a banner that names
    it and offers `CONTAINER_SHELL=/bin/bash make exec PROFILE=<name>` for an
    image that does not ship it.
- One command: `make exec PROFILE=<name> CMD='<command line>'` runs that one
  command line and allocates no terminal.
  - `CMD` counts only when it is given on the command line of `make`, or in
    the `MAKEFLAGS` of a parent make, which carries the command line it was
    given. A `CMD` that is only in the environment, as a CI job may export for
    its own reasons, is ignored and the target opens a shell. `unexport CMD`
    also takes it out of the environment of the recipe of every target of this
    Makefile; nothing in the repository reads one.
  - The container's `CONTAINER_SHELL` parses the line, once, as the argument of
    `-lc --`. Make does not evaluate it, so a `$(shell ...)`, `$(info ...)` or
    `$(error ...)` in it runs, prints and stops nothing on this machine, and
    the shell that started `make` and docker do not read it again. This holds
    for this Makefile alone: a parent `make` that does not `unexport CMD`
    expands the `$(...)` in a `CMD` it is given, on its command line or in its
    `MAKEFLAGS`, before this one starts, so the text of `CMD` is input to that
    parent `make` as well. Quotes, `$`, backticks, `;`, `&&`, a glob, a
    backslash, a newline and a leading dash mean what they mean when typed into
    that shell, and `$HOME` is written `$HOME`, not `$$HOME`. The one change is
    that leading white space (spaces and tabs) is lost, as it is from the value
    of any variable of `make`; white space at the end is kept.
  - The line is part of the command line of `make` and of `docker exec` on this
    machine, so it is in the process list while they run and in the history of
    the shell it was typed into. No secret belongs in `CMD`; a credential is
    named by its variable, which the container's shell expands.
  - The shell is a login shell (`-l`), as the check of a bundle's commands runs
    it, because the node feature sets the path of the global npm tools for a
    login and a plain `docker exec` does not have it. The default
    `CONTAINER_SHELL` is zsh, which reads `~/.zshenv` in every invocation,
    where the startup block sources the credentials a profile pushes
    ([Secrets model](#secrets-model)) and `shell.env`, so a command given with
    `-lc` sees them. With `CONTAINER_SHELL=/bin/bash` a command given with
    `-lc` sees neither, because the image's `~/.bashrc`, where the block is
    appended for bash, returns early for a shell that is not interactive. Use
    the default shell for a command.
  - Standard input is passed through, so a pipe into the target reaches the
    command, as in `printf x | make exec PROFILE=<name> CMD=cat`. With no
    terminal, the command's standard output and error stay two streams and come
    through as written. What the shell's startup files print comes first, such
    as the `notice:` line of an expired credential.
  - The target exits as the command does and prints nothing of its own on
    success. When the command fails, the output ends with an `Error N` line,
    with `N` the status the command exited with; the words in front of it
    depend on the version of make. Make itself exits 2 whatever `N` is, so a
    caller that needs the status reads it from that line and never from the
    status of `make`.
  - A blank `CMD` is refused with `CMD is empty` before a container is looked
    for. `CMD` without `PROFILE` gets the refusal every acting target gives, and
    a profile with no container gets the message of the other container
    targets, which names `make up PROFILE=<name>`. A container that exists but
    is stopped is for `make start PROFILE=<name>`.

## Certificate lifecycle

A remote engine is reached over mTLS: the docker daemon authenticates the
laptop's client certificate, and the laptop authenticates the daemon's server
certificate, both signed by a certificate authority created once per instance.

Three lifetimes govern that material (`CERT_CA_DAYS`, `CERT_SERVER_DAYS`,
`CERT_CLIENT_DAYS`; defaults and validation are documented in
`docs/environment-files.md`'s "Certificate lifetimes" section, the single place
they are defined).

Certificate material is persisted under `certs.DEFAULT_CERTS_ROOT` /
`instances.certs_root()`: `$DOCKER_CONFIG/certs/<instance>/`, or
`~/.docker/certs/<instance>/` when `DOCKER_CONFIG` is unset
(`docs/environment-files.md`'s "Instances" section, `DOCKER_CONFIG` entry, the
single place that default is defined). `<certs-root>` stands for that root in
the list below:

- CA (`ca-key.pem`, `ca.pem`)
  - Default lifetime: 3650 days
  - Persisted at: `<certs-root>/<instance>/ca/`
- Server (key, certificate)
  - Default lifetime: 365 days
  - Persisted at: Nowhere: generated and published in one step, never written
    under `<certs-root>/<instance>/`; published to Parameter Store for an EC2
    instance, to the instance's Key Vault (as the `tls-server-key`,
    `tls-server-cert` and `tls-ca` secrets) for an azure engine, and to the
    project's Secret Manager (the same three secret names under the instance's
    secrets prefix, with the `tls-checksum` checksum secret beside them) for a
    gcp engine
- Client (`key.pem`, `cert.pem`)
  - Default lifetime: 90 days
  - Persisted at: `<certs-root>/<instance>/`

- The client certificate's ninety-day lifetime is the one an operator actually
  lives with day to day, and it is sustainable only because rotating it is
  cheap.
- `make cert-status` reports a `RENEW` line, naming the exact
  `gd-cert-lifecycle INSTANCE=<name>` invocation that clears it, once a client
  certificate is inside its warning window (`CERT_WARN_DAYS`, default 14 days).
- Running that invocation's "Rotate client certificate" operation
  (`.agents/skills/gd-cert-lifecycle/SKILL.md`) issues a fresh client key and
  certificate from the same CA and installs them atomically.

**Rotating a client certificate touches nothing on the instance.**

- The daemon holds only `ca.pem` and accepts any client certificate that chains
  to it, so a replacement signed by the same CA is accepted the moment it is
  presented.
- No Parameter Store entry is written, the daemon is never restarted, no
  `terragrunt apply` runs, and the docker context needs no update since it
  already points at `cert.pem`/`key.pem` by path.
- The CA itself is never reissued by a rotation, because reissuing it would
  invalidate every certificate it already signed, including the server
  certificate the daemon is already serving, which would take the instance off
  the air until a new server key is published and the daemon restarted.
- This is also why a client rotation is not a substitute for revoking access:
  Docker supports neither CRL nor OCSP, so the superseded client certificate
  stays cryptographically valid until its own `notAfter` passes.
- Removing the principal's `ssm:StartSession` grant is what actually renders a
  certificate inert, because a certificate authenticates but IAM authorizes, and
  a certificate is useless without the tunnel it authenticates inside.
- An azure engine's revocation is the same sentence in that cloud's vocabulary:
  removing the principal's Azure Relay Sender role on the namespace, or deleting
  the hybrid connection itself, is what renders a certificate inert, because the
  sender half of the couple is what a laptop certificate authenticates inside,
  and Entra authorizes that half.
- A gcp engine's revocation is the same sentence twice over: IAM authorizes the
  tunnel half (removing the operator's Owner grant or
  `roles/iap.tunnelResourceAccessor` role renders the laptop uncouplable), and
  the material half is boot-applied, so deleting the instance's five Secret
  Manager secrets, or publishing new material whose checksum the VM has not yet
  applied, is what makes the old server material inert at the next boot, when
  the startup script's drift comparison finds nothing to serve or something
  different to serve.

## Transport

The security group behind a remote instance (an azure engine: its network
security group, one rule list kept empty for the same reason) carries zero
ingress rules: no packet from the network reaches the docker daemon, only the
loopback listener `127.0.0.1:DOCKER_TLS_PORT` on the instance itself.

Reaching that listener from the laptop is two independent factors stacked on top
of each other, each answering a different question (spec Section 3.6.2), and
neither substitutes for the other:

- **The SSM port forward**
  (`.claude/plugins/devcontainer/scripts/devcontainer_config/transport.py`,
  E6-F2-S1-T1) maps the loopback listener to a local port on the laptop with
  `aws ssm start-session --document-name AWS-StartPortForwardingSession`, with
  no SSH element anywhere in the argument vector.
  - `ssm:StartSession` scoped to that document decides *who may open the tunnel
    at all*, and, since Docker supports neither CRL nor OCSP, revoking it is the
    only revocation mechanism this platform has.
- **mTLS over that tunnel** (`transport.ensure_context`/`transport.handshake`,
  E6-F2-S1-T2) decides *who may command the daemon once the tunnel is open*.
  - An SSM grant alone is coarse: without the client certificate, anyone whose
    policy permits `ssm:StartSession` would drive the engine.

Once the forward answers, `transport.ensure_context` creates or updates the
docker context `<repo-slug>-<instance>` (`general-dev-<instance>` in this
repository) to address `tcp://127.0.0.1:<the allocated port>` and carry the
`ca`, `cert` and `key` files the layout fixes under `<certs-root>/<instance>/`.

- An existing context is updated in place rather than deleted and recreated.
- An existing context whose endpoint is `ssh://` is refused by name and left
  completely untouched.
- Nothing creates such a context; one that survives on a machine is the only
  record of what that machine was pointed at, and silently rewriting it would
  destroy that record.
- VS Code Dev Containers needs no transport of its own: it follows the active
  docker context, so pointing the context at the forward points the editor at it
  too.

`transport.handshake` then completes a `docker version` handshake against that
context, retried until it answers and bounded by `DOCKER_HANDSHAKE_TIMEOUT`
(`docs/environment-files.md`), reporting the daemon's API version, which must be
at least 1.44 for mTLS on a TCP listener with a rootless daemon, and whether it
reports running rootless.

**Four transports, one kind dispatch.** `make connect-start` resolves the
instance, reads the engine's kind off the address block resolution exports
(`docs/environment-files.md`) and opens the matching transport: an `ssh` engine
(an `engine.json` manifest) runs the ssh form, an `azure` engine the azure relay
form, a `gcp` engine the gcp IAP tunnel form, an `ec2` instance the ssm form.

- `DEVCONTAINER_TRANSPORT` is a guard on that dispatch, never the selector.
- Unset, the kind alone decides, which is why an operator naming an ssh engine
  sets no variable.
- Set, the value must agree with the kind (`ssm` behind an ec2 instance, `ssh`
  behind an ssh engine, `relay` behind an azure engine, `iap` behind a gcp
  engine, each contradiction refused symmetrically) or the run exits non-zero
  naming the conflict, and any other value exits non-zero naming the variable,
  the offending value and the accepted values.

An EC2 instance, or no instance named at all, runs

```sh
PYTHONPATH=.claude/plugins/devcontainer/scripts:packages/gd-kit/src \
  python3 -m devcontainer_config.forwards \
  open --instance-id <id> --context <context> --profile <profile> \
  --region <region>
```

which is the same connection the operator targets make with, real values
substituted from the instance's per-instance id store (the id) and from the
environment or `shell.env` (the region and the profile, which have no default).

- The id store is the `instance-id` file under `<certs-root>/<instance>/`,
  written by `make instance-link` and recorded automatically by
  `make instance-deploy` at apply time, and the `Makefile`'s own `connect-start`
  target issues the command behind its ssm route.
- `transport.resolve_transport` reads the identical `DEVCONTAINER_TRANSPORT`
  inside the transport's own connect handler too, refusing before touching AWS
  or docker at all unless it is `ssm`.
- This path establishes the SSM forward exactly as `start` does, then ties in
  the two calls `start` alone never makes, `transport.ensure_context` and
  `transport.handshake`. It never runs `docker context use`: the machine's
  active docker context stays as it was, and `make remote` is the target that
  makes the engine's context the active one.
- The daemon is managed by `devcontainer_config.forwards`, not run in the
  foreground: the connect recipe spawns the command above as a detached process
  (unbuffered stdout streaming into a per-instance log), polls for its
  `Connected:` announcement, printed only after the handshake answered, records
  the daemon's pid, command, log and forwarded port beside the instance's
  certificate material, and returns once all of that is confirmed.
- A child that dies first or never announces surfaces with its log tail, and
  nothing is retried behind a failure.
- The forward stays open after the command returns, so a subsequent `make build
  PROFILE=<name>` of a profile on that instance reaches the `tcp://` context
  directly; the lifecycle targets manage it afterwards: `make connect-status`
  (per instance or `ALL=1`), `make connect-stop` (SIGINT first, then the
  port-closed verification), `make connect-refresh` (re-runs the recorded
  command, for an expired SSO session or a dropped tunnel) and
  `make connect-list`.
- `--certs-root` defaults to `certs.DEFAULT_CERTS_ROOT`, the same `<certs-root>`
  root `make cert-status` and the certificate material above use, and only needs
  overriding for a test fixture or an alternate checkout layout.
- The ssm transport installs no SSH configuration block, spawns no `ssh`
  process, and names no `AWS-StartSSHSession` document; it requires no key on
  the instance, and the instance is provisioned without one.
- The `--context` value (and the `REMOTE_DOCKER_CONTEXT` the Makefile derives it
  from, `config.env`, operator-overridable) must carry the `<repo-slug>-` prefix
  `instances.docker_context_prefix` derives from `repo.repo_slug`
  (`general-dev-` in this repository, not a literal to copy into a fork).
- `transport.instance_from_context_name` raises `InvalidContextNameError` on any
  context name that does not start with it, since that prefix is the single
  place the bare instance name is recovered for certificate lookup.

**The ssh transport, for an SSH engine.** The value `ssh` runs the same
`forwards open` lifecycle with the ssh flag form
(`--name/--host/--port/--user/--docker-addr/--context`), reaching a generic SSH
engine (one declared by a `remote-instances/<name>/engine.json` manifest;
`python3 -m devcontainer_config.cli engine-init` scaffolds one) through
`devcontainer_config.transport_ssh`.

- The forward is a managed `ssh -N -L` local forward (`BatchMode` and
  `ExitOnForwardFailure` set, the operator's own identity and agent, no key flag
  and no remote command) to the engine's docker address.
- The context is a plain `tcp://127.0.0.1:<port>` context with no certificate
  material; readiness is the local port accepting a connection, bounded by
  `SSH_FORWARD_TIMEOUT`; and the `Connected:` announcement and teardown
  discipline are the same as the ssm transport's.
- The destination differs by platform: a Linux endpoint typically serves an
  absolute Unix socket path, while a Windows endpoint requires a tcp destination
  (Windows OpenSSH cannot forward to named pipes or Unix sockets), normally
  Docker Desktop's `tcp://localhost:2375` ("Expose daemon on
  tcp://localhost:2375 without TLS").
- A forward failure whose destination is a socket path states that guidance
  explicitly, and `engine-init --docker-addr`'s help states it at scaffold time.
- No AWS value is required: an SSH engine opens no session, so the region,
  profile and instance-id guards apply to the ssm branch alone.

**The azure transport, for an azure engine.** An azure engine runs the same
`forwards open` lifecycle through `devcontainer_config.transport_azure`, with an
Azure Relay hybrid connection in place of the tunnel.

- The VM holds the relay's listener end (a unit on the VM that dials *outward*
  to the relay service), and the laptop's daemon is the sender half, opening one
  sender connection per docker API call, each authorized by an Entra token
  carried in the request header and never the query string.
- The token comes from `az account get-access-token` against the relay's
  audience, lives roughly an hour, and is cached with a refresh margin; a 401
  invalidates the cache and retries once with a fresh token before failing
  naming `az login` as the remedy.
- The VM-side listener stops itself when idle (azure bills listener-hours while
  a hybrid connection has a connected listener), so before binding the local
  port the connect flow starts it again with one synchronous
  `az vm run-command invoke`, bounded by `AZURE_LISTENER_START_TIMEOUT`.
- A cold start on a freshly started VM can take tens of seconds, and the flow
  waits behind it deliberately rather than letting the first docker call die on
  a 404 no-listener answer.
- The one-shot `verify` never starts the listener: a 404 there is diagnosed with
  the `make connect-refresh` remedy, which re-runs the daemon's recorded command,
  listener start included.
- Everything past the relay pipe is the shared machinery: the context is created
  or updated by the same `transport.ensure_context`, carries the same client
  certificate, dials `tcp://127.0.0.1:<port>` with the same SAN requirement, and
  completes the same `docker version` handshake.
- No AWS value is required here either: an azure engine's addressing record, not
  an instance id or a region, is what this branch reads.

**The gcp transport, for a gcp engine.** A gcp engine runs the same
`forwards open` lifecycle through `devcontainer_config.transport_gcp`, with a
Google IAP TCP tunnel in place of the tunnel machinery the other kinds own.

- The tunnel is gcloud's own process: the daemon composes one `gcloud compute
  start-iap-tunnel <vm> <port> --local-host-port=127.0.0.1:<allocated-port>
  --zone <zone> --project <project>` argument vector, supervises the child, and
  parses nothing from its output; readiness is the local port accepting a real
  connection (bounded by `GCP_TUNNEL_CONNECT_TIMEOUT`), the same
  decided-by-a-connection-attempt contract every other transport keeps.
- Authentication is the operator's ambient `gcloud auth login` session: IAP
  forwards the dial only after IAM accepts that identity, and gcloud owns the
  token and its refresh, so there is no token cache here; an expired session
  kills the child, and the diagnosis names `gcloud auth login` and a forward
  refresh as the remedy.
- The remote end is the VM's nic0 internal address, which is why the daemon
  there binds `0.0.0.0` rather than loopback, and why the VPC's single ingress
  rule (`35.235.240.0/20` to the TLS port) is the network boundary: the tunnel
  is transport, the mTLS context is trust.
- IAP ends idle sessions at roughly one hour, and gcloud reestablishes the
  listener on its own; during such a drop the daemon's whole job is keeping the
  child process alive, which supervision does.
- One caveat is carried rather than worked around: return traffic sent after a
  client half-closes is not guaranteed to arrive on an IAP tunnel, and a
  protocol that half-closes and waits for a final reply could lose it. Docker's
  HTTP/1.1 and gRPC traffic closes cleanly after the response it needed, so the
  daemon states the caveat and changes nothing below the tunnel gcloud owns.
- Everything past the tunnel pipe is the shared machinery: the same
  `transport.ensure_context`, the same client certificate, the same SAN
  requirement, the same `docker version` handshake, and the boot-applied
  material wait (`GCP_MATERIAL_APPLY_TIMEOUT`, `GCP_PROVISIONED_TIMEOUT`) in
  place of an install step.
- No AWS value is required here either: a gcp engine's addressing record, not an
  instance id or a region, is what this branch reads.

**A killed deploy leaves the state lock behind.**

- `make instance-deploy` runs Terragrunt, whose state backend takes one lock per
  instance while a plan or apply runs, and a deploy killed mid-plan (an
  interrupted terminal, a closed laptop) can leave that lock in place.
- The next deploy's plan then fails acquiring it, naming
  `Error acquiring the state lock` and the lock id.
- Terragrunt can also exit zero on a plan that actually failed, so the deploy
  does not trust the exit status: a plan that produces no success marker, or
  fails outright, has its captured output printed to stderr along with the
  remedy.
- The remedy is the lock id that output names: from the instance's own directory
  run `cd remote-instances/<name> && terragrunt force-unlock <lock-id>`, then
  re-run the deploy.
- `terragrunt output -json` after an azure apply is captured the same way and
  gets the same treatment.
- A lock is never forced as a matter of course: force-unlocking while another
  operation genuinely holds it is what invites concurrent state writes, so the
  id always comes from the failed run's own printed output.

**The SAN requirement, and its symptom.**

- TLS validates the name the *client* dials the daemon with, and the client
  dials `127.0.0.1` through the loopback forward, so the server certificate must
  carry `IP:127.0.0.1` and `DNS:localhost`, never the instance's own hostname or
  private address.
- A server certificate issued for either of those produces a handshake failure
  that names neither the forward nor the SANs.
- A real example, captured against a deliberately mis-issued certificate, reads
  `tls: failed to verify certificate: x509: certificate is valid for 10.0.0.5,
  not 127.0.0.1`: prose that reads like a tunnel, security-group or daemon
  problem before it reads like a certificate one.
- `transport.diagnose_handshake_failure` exists to close that gap: it recognizes
  that shape (and the related `x509: cannot validate certificate for 127.0.0.1
  because it doesn't contain any IP SANs`) and states the SAN requirement, both
  required values, and the `gd-cert-lifecycle INSTANCE=<name>` invocation that
  reissues the server certificate, instead of surfacing the bare TLS error.
- A connection failure, whether the forward not established or the daemon not
  listening, is translated into a distinct diagnosis naming the forward instead,
  so the two causes are never conflated.

## Secrets model

Two halves, deliberately separate.

- Configuration, meaning `shell.env`, is per-developer setup with no credential
  in it. A build seeds it into the container's fresh workspace volume; the two
  kinds that still hold a store copy (azure and gcp) have their copy published
  so their container can bootstrap itself from the store.
- Credentials never touch any store at all: each one is resolved on the
  developer's machine, from a source only that machine holds, and pushed over
  the docker context of the engine the profile names straight into the
  container.

```mermaid
flowchart LR
  subgraph laptop["laptop (the only place credentials resolve)"]
    profile["profile secrets\n(names credentials, holds no values)"]
    keychain["macOS keychain"]
    gitcred["git credential helper"]
    sso["aws SSO session\n(aws configure export-credentials)"]
  end
  store["the azure or gcp store\n(shell.env copy,\nno credentials)"]
  subgraph container["container"]
    frag["~/.hostcreds/*.env\n(one fragment per credential)"]
    startup["shell startup block\nexports each named variable"]
  end

  profile -- "make creds-init PROFILE=<name>\nstores what it names" --> keychain
  profile --> gitcred
  profile --> sso
  keychain & gitcred & sso -- "`make push-creds PROFILE=<name>:
      resolve on the laptop,
      pipe over docker stdin
      (never on a command line)`" --> frag
  frag --> startup
  store -- "postCreate fetch\n(azure and gcp)" --> container
```

The configuration half:

```text
make init
    │
    ▼
shell.env (local, gitignored)
    │
    │  the build seeds the transformed payload
    ▼
shell.env in the workspace volume
    (azure and gcp: push-secrets.sh publishes the
     same payload to the kind's store, and postCreate
     fetches it when the seeded file is absent)
```

- Local mode: the file exists on disk (created by `make init`), and the build
  writes it into the workspace volume as it is, over standard input.
- Remote mode: a build clones origin into the volume, which carries no
  gitignored file, so the build seeds the transformed payload straight after
  the clone, fresh on every rebuild. The azure and gcp kinds also keep a store
  copy their container's postCreate reads when the seeded file is absent.
- Seeded-engine mode (local, SSH and EC2): the wrapper finds `shell.env` on
  disk and sources it; no store is consulted, and a container of one of these
  kinds that somehow has no file is failed with the rebuild remedy, never sent
  to a store.
  - `make push-secrets` against an SSH instance refreshes `shell.env` in the
    running container over stdin, so a config change needs no rebuild; on an
    EC2 instance the same command refuses, naming the rebuild that reseeds the
    container.
  - Every channel renders through one shared transform
    (`.devcontainer/remote-docker/config-payload.sh`), so the seed and the two
    store publishes are byte-identical flavors.
- Azure-engine mode: the instance's configuration file lives in its own Key
  Vault as a secret, and the container fetches it with the VM's user-assigned
  managed identity, with no stored credential anywhere.
  - The build injects `DEVCONTAINER_ENGINE_KIND=azure` and the instance's vault
    name (read from its relay address record) into the container's environment.
  - The postcreate wrapper, seeing the azure kind, exchanges an identity token
    from the instance metadata endpoint for the `shell-env` secret over the
    vault's REST endpoint.
  - The VM identity carries Key Vault Secrets User on that vault (read only,
    never an Officer role), so the container's bootstrap can never rewrite what
    the laptop publishes; a build on an azure engine with no vault named is
    refused before anything runs.
- Gcp-engine mode: the same shape against the gcp surface. The instance's
  configuration file lives in Secret Manager in the project the engine address
  record names, as `<prefix>-shell-env` under the record's secrets prefix.
  - The build injects `DEVCONTAINER_ENGINE_KIND=gcp`, the project
    (`DEVCONTAINER_GCP_PROJECT`) and the prefix (`DEVCONTAINER_SECRETS_PREFIX`),
    both read from the address record the deploy wrote.
  - The postcreate wrapper, seeing the gcp kind, exchanges a metadata-server
    token for the VM's default service account, then reads the secret over
    Secret Manager's REST endpoint and decodes its base64 payload, with the
    same umask and remedy discipline the other modes apply.
  - The VM's default service account carries read access to its own project's
    secrets, so the container's bootstrap can never rewrite what the laptop
    publishes; a build on a gcp engine with no project or prefix resolved is
    refused before anything runs.
- The pushed `shell.env` is the local one transformed for remote: proxy disabled
  and removed (no laptop tinyproxy on a remote engine), `BASH_ENV` pointed at the
  remote workspace path, stale PATH prepends dropped.
- The instance role can only **read** `/devcontainer/*` parameters; writes
  happen from the laptop with SSO credentials.

The credential half (hostcreds):

```text
profile secrets and accounts (host)
    │
    ▼
keychain / git credential fill /
aws configure export-credentials
resolved only on the host
    │
    │  make push-creds PROFILE=<name> (host)
    ▼
one <NAME>.env fragment per credential, piped over docker exec
stdin, never on an argument
    │
    ▼
container: ~/.hostcreds/, with the modes a push sets; the
accounts also seed ~/.git-credentials; the startup block sources
every fragment
```

- The `secrets` of the profile name each credential; the values themselves live
  only in the macOS keychain, git's own credential helper and the developer's
  AWS SSO session.
  - The container resolves nothing: `make push-creds PROFILE=<name>`, which a
    build runs as its last step and `make up PROFILE=<name>` runs for a
    container that exists, resolves every value on the host and writes one
    `<NAME>.env` fragment per credential into the container's `~/.hostcreds/`,
    with the modes [What a push writes](profiles.md#what-a-push-writes) lists.
  - Any value that cannot be resolved aborts the push before it writes anything,
    so a container never ships a subset of the profile.
- The push rides the docker context of the engine the profile names, so it is
  identical on either engine: local and remote differ only in which context
  that is, and the fragments, the mode checks and the git seeding are
  byte-for-byte the same either way.
  - The remote engine needs no extra credential path of its own.
- postCreate appends the hostcreds startup block to `~/.bashrc` and `~/.zshenv`
  (rendered by `devcontainer_config.cli shell-block`, marker-guarded, required;
  the provisioning-flow list above marks it so).
  - Every shell afterwards sources each fragment in sorted order, exporting the
    credential under its secret name.
  - An `aws.export` session exports the three standard AWS variables plus the
    raw document under `AWS_EXPORT_<PROFILE>` (see environment-files.md), and
    past its expiry prints one notice line on stderr, `notice: <NAME> expired;
    refresh with: make push-creds PROFILE=<name>` (the profile that was
    pushed), and exports nothing.
- A rebuild wipes the credentials by design: `~/.hostcreds` lives in the
  container's own filesystem, not a volume, so a rebuilt container starts with
  none; the build that created it has already pushed a fresh set as its last
  step.
  - `make verify-container PROFILE=<name>` re-checks inside the container each
    item the profile declares, and names what the container holds that the
    profile does not ([Verifying](profiles.md#verifying)), on either engine.

The full reference (credential names, keychain items, the scanner integration)
is `docs/environment-files.md`'s "Host credentials (hostcreds)" section; the
ordered setup sequence, with a verification step after each stage, is
`docs/environment-setup.md`.

## devcontainer file contract

- `.devcontainer/` is self-managed: nothing regenerates the directory, and
  changes here stay (provenance and license attribution: `NOTICE`).
- `shell.env` + `devcontainer-environment-variables.json` come from `make init`
  (or the `gd-env-setup-local` interview, whose `render` step writes the same
  files from your answers).
  - After changing either, re-run `make push-secrets` on an azure or gcp
    instance so the store copy matches (an SSH instance takes a running-copy
    refresh; an EC2 build seeds the file fresh, so it needs no push at all).
- The two secret-file entries in `.gitignore` are committed here; any new
  private file joins them the same way.

## Plugin and skills

- The Claude Code plugin is an inbound integration, and it is the repository
  root: its one manifest is `.claude-plugin/plugin.json` (`name: devcontainer`),
  and its `skills` field names `.agents/skills`.
- The manifest enumerates no skill: the skill set is discovered from that
  directory, so the manifest never drifts from what is actually present there.
  `tests/test_release_manifest.py` fails a malformed manifest.
- `.claude/plugins/devcontainer/` holds only `scripts/`, the
  `devcontainer_config` Python package the make targets run. It is not a plugin
  and carries no manifest. It imports `gd_kit`, the shared release and
  repository tooling in `packages/gd-kit`, so every command that runs it puts
  both source trees on `PYTHONPATH`; [gd-kit.md](gd-kit.md) describes the
  package.
- `.claude/settings.json` registers no marketplace for the plugin: it installs
  from its release tag, never from this folder, because a folder registration
  would load a second copy of it. `tests/test_release_manifest.py` fails a
  `directory` registration of this checkout.

The slash commands `/devcontainer:gd-<name>` come from the released plugin.
[Releasing the plugin](skills.md#releasing-the-plugin) describes the release
that carries them.

- `.agents/skills/` is the canonical, agent-agnostic skills home, where every
  skill lives at `.agents/skills/<name>/SKILL.md` under a `gd-`-prefixed name
  and cross-references between skills use the bare `gd-<name>` form.
- Other agents read `.agents/skills/` directly; nothing copies skill bodies
  anywhere, so no surface can drift from the canonical roster.

The canonical roster list lives in [skills.md](skills.md): one item per skill
directory under `.agents/skills/`, with the per-skill summaries and the
families they fall into.

- `tests/test_skill_lint.py`'s `check_plugin` asserts that list's item set and
  the directory set are equal, so the list cannot drift from what is actually
  installed, and enforces the rest of the structural contract in the same run:
  - Every `SKILL.md` opens with a `---`-delimited frontmatter block holding a
    non-empty `description` no longer than 500 characters, and a `name`
    matching its directory and the `^gd-[a-z0-9]+(-[a-z0-9]+)*$` pattern. A
    description folded onto indented lines with `>-` is measured as the one
    line it joins into.
  - Every skill that declares `Interview backend: <backend>` restricts
    `<backend>` to one of `answers.BACKENDS`, and gives a `## Questions` list of
    `field: prompt` items whose field names, as a set, equal
    `answers.required_fields({"backend": <backend>, "host_proxy": True})`;
    the comparison always runs with the host-proxy branch enabled, regardless
    of what the skill's own backend or interview flow would actually ask, so
    `host_proxy_url` is always an expected field in every skill's list.
  - A required field the list omits and a declared field that is not a real
    `answers` field each produce their own finding; a declared field that is a
    real `answers` field but is not required for `<backend>` produces a third
    finding, distinct from the invented-field case.
  - Every skill's `## Checks` list has one item per check, with `Prevents`,
    `Failure message` and `Remedy` items nested under it, and must have a unique
    check name, a unique `Failure message`, and a non-empty `Remedy` in every
    item.
  - A `SKILL.md` with no `## Checks` list, or an item of it with no nested items
    at all, is treated as having no check there and produces no finding; an item
    whose nested items are not exactly those three is a finding, and the
    `Prevents` text is never validated.
  - Every bare `gd-<name>` reference, in any `SKILL.md`, in `docs/skills.md`, or
    in this document, names a skill present in the roster.
