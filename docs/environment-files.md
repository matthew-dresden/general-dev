# Environment files

Two files configure this devcontainer. Both are gitignored and carry
per-developer identity and configuration that must not reach git (developer
name, git provider, proxy settings and feature toggles). Each has a committed
`.example` alongside it. A credential is in neither: a profile names it in
`secrets`, this machine pushes it into the container, and the git identity and
the AWS configuration are the profile's too, as [Host credentials
(hostcreds)](#host-credentials-hostcreds) and [profiles](profiles.md)
describe.

- `shell.env`
  - Example: `shell.env.example`
  - What it is: Environment sourced by every shell in the container
- `devcontainer-environment-variables.json`
  - Example: `devcontainer-environment-variables.json.example`
  - What it is: Saved answers for the setup interview; `render` regenerates
    `shell.env` from them

```bash
cp shell.env.example shell.env
cp devcontainer-environment-variables.json.example devcontainer-environment-variables.json
```

`make init` performs exactly these copies and never overwrites an existing file.

- Then replace every `<PLACEHOLDER>` in them.
- These two files are not a container. A container is built from a profile in
  a profiles repository, with the keychain items it names, which
  [steps 4 to 9 of the runbook](environment-setup.md#4-get-the-profiles-repository)
  set up.

## Filling them out with Claude

These files are structured enough to delegate. From the repo root:

```text
Read docs/environment-files.md and shell.env.example, then create shell.env
for me. My git provider is github.com, my default branch is main, and I am
on <macOS|Linux|WSL>. I am not behind a corporate proxy.
```

> Ask Claude to write these files, never to *invent configuration values*. A
> proxy address that looks plausible but is wrong fails at provisioning, which
> is a slower and more confusing failure than a missing value.

### The interview route, with a worked example

The `gd-env-setup-local` and `gd-env-setup-remote` skills ask a fixed question
set: the `FIELDS` schema in the plugin's `answers` module is its single source
of truth, so every agent asks exactly these questions and nothing else.

- Conditional questions appear only when the branch they belong to is taken:
  `host_proxy_url` when `host_proxy` is true, and the three `remote_*` fields
  when the backend is remote.

A worked local interview:

```text
agent: Which docker context is this machine's local engine?
you:  orbstack

agent: Your developer name, as tooling should label work?
you:  Matthew Dresden

agent: Behind a corporate proxy? (true/false)
you:  false
```

- The values above are illustrative; validation refuses anything still
  bracketed.

- Nothing is written until every answer validates.
- An unreplaced `<placeholder>`, an empty value, or a git provider carrying
  `https://` is each refused by name, and an abort after the first answer leaves
  the working tree exactly as it was.
- When every answer validates, `render` writes both files in one pass.

Remote adds three questions after the first (`i-` instance id, region, profile);
the transcript is otherwise identical.

### Where each file's content goes

```mermaid
flowchart TD
  ex["committed examples\n(make init copies these)"]
  se["`shell.env,
      env-variables.json
      (gitignored, on the laptop)`"]
  hc["profile secrets\n(profiles repository, names credentials only)"]
  kc["macOS keychain /\ngit credential helper /\naws SSO session"]
  ctr["container"]

  ex -- "fill or interview + render" --> se
  hc -- "make creds-init PROFILE=<name>\nstores what it names" --> kc
  kc -- "make push-creds PROFILE=<name>\nresolves and delivers\nover stdin" --> ctr
  se -- "every build seeds the payload\n(azure and gcp also publish it)" --> ctr
```

Credentials never ride the configuration path: the seeded payload, like the
store copies the azure and gcp kinds still hold, carries only the
credential-free `shell.env`. See [Host credentials
(hostcreds)](#host-credentials-hostcreds) below for the credential half.

## What each value does

`shell.env.example` documents every variable inline. The ones that stop
provisioning if wrong:

- `DEFAULT_GIT_BRANCH`: unset fails the build immediately
- `GIT_PROVIDER_URL`: host for the credential helper and SSH→HTTPS rewrite
- `HOST_PROXY`: `true` requires a reachable `HOST_PROXY_URL` or the build fails

- `BASH_ENV` points at the **in-container** path
  (`/workspaces/general-dev/shell.env`, the same path in every container), not
  a host path; the same file is at a different location depending on which side
  reads it. `shell.env.example` already holds that literal, whatever the
  checkout's folder is called, so there is nothing to fill in.

## Host differences

Most values are identical across hosts. These are not.

### Reaching a host proxy from the container

Only relevant when `HOST_PROXY=true`.

- macOS (Docker Desktop / OrbStack)
  - `HOST_PROXY_URL`: `http://host.docker.internal:3128`
  - Why: resolves to the host automatically
- Windows + WSL
  - `HOST_PROXY_URL`: `http://host.docker.internal:3128`
  - Why: same, provided Docker Desktop's WSL integration is on
- Linux
  - `HOST_PROXY_URL`: `http://172.17.0.1:3128`
  - Why: `host.docker.internal` does not exist; use the docker0 bridge address,
    or add `--add-host=host.docker.internal:host-gateway`

Confirm the bridge address on Linux:

```bash
ip -4 addr show docker0 | awk '/inet /{print $2}' | cut -d/ -f1
```

### Running the proxy itself

One script serves all hosts, `.devcontainer/tinyproxy-daemon.sh`, with wrappers
under `nix-family-os/` and `wsl-family-os/` for discoverability. It detects the
host family and picks `ss` or `lsof` automatically.

- macOS
  - Install tinyproxy: `brew install tinyproxy`
  - Run from: a normal terminal
- Linux
  - Install tinyproxy: `sudo apt-get install tinyproxy`
  - Run from: a normal terminal
- Windows
  - Install tinyproxy: `sudo apt-get install tinyproxy` inside WSL
  - Run from: a **WSL** shell, not PowerShell

- Settings live in `.devcontainer/remote-docker/config.env` alongside the rest
  of the host-side configuration, so nothing has to be exported by hand.
- Only `TINYPROXY_UPSTREAM_HOST` has no default; set it there or in your
  environment:

```bash
make proxy-start
make proxy-status
make proxy-restart
make proxy-stop
```

- `TINYPROXY_UPSTREAM_HOST`: *(none, required)*
- `TINYPROXY_UPSTREAM_PORT`: `8080`
- `TINYPROXY_PORT`: `3128`, must match the port in `HOST_PROXY_URL`
- `TINYPROXY_READINESS_TIMEOUT` / `TINYPROXY_STOP_TIMEOUT`: `10`
- `TINYPROXY_STATE_DIR`: `~/.devcontainer-proxy`, override to run more than one

Starting the proxy does not make the container use it: set `HOST_PROXY=true` and
`HOST_PROXY_URL` in `shell.env` for that.

### Line endings on Windows

- A checkout on a Windows filesystem can carry CRLF, which breaks shell scripts.
- The wrapper normalizes `.devcontainer` automatically when it detects WSL.
- Avoid the problem at source by cloning inside the WSL filesystem (`~/...`, not
  `/mnt/c/...`), which is also markedly faster.

### The local docker context

- `make disconnect` returns docker to the local engine, whose context name
  differs by host.
- `LOCAL_DOCKER_CONTEXT` in `.devcontainer/remote-docker/config.env` is
  optional: unset (or empty), every consumer resolves the local engine's
  context to the one `docker context show` names active, so a host that
  sets nothing follows its own engine whatever installed it. `docker
  context show` failing or answering nothing refuses the run, naming the
  variable and the command.
- Set `LOCAL_DOCKER_CONTEXT` to pin one context by name; it then decides for
  `make disconnect`, for `ENGINE=local` and for the local engine entry of
  `make list-containers`, and a name docker cannot answer for refuses the
  run, with `make disconnect` listing the contexts that exist. For
  reference, the name each provider's context carries:

| Host | Typical name |
|---|---|
| macOS with OrbStack | `orbstack` |
| macOS with Docker Desktop | `desktop-linux` |
| Linux | `default` |
| Windows + WSL | `default` |

- `make disconnect` and `make local` switch the machine-wide context, which
  every terminal shares.
- To address the local engine from one terminal without switching anything,
  prefix `ENGINE=local` instead; see
  [environment-setup.md](environment-setup.md)'s "Working with several engines
  at once".

### Prerequisites for a build

- aws CLI v2
  - macOS: `brew install awscli`
  - Linux / WSL: distro package or AWS installer
- session-manager-plugin
  - macOS: `brew install --cask session-manager-plugin`
  - Linux / WSL: AWS `.deb`
- devcontainer CLI
  - macOS: `make devcontainer-cli`
  - Linux / WSL: same
- git, python3
  - macOS: Xcode command line tools
  - Linux / WSL: usually preinstalled

A build needs no `jq`. `up` and `reopen` need it, because they read the
workspace folder with it:

- jq
  - macOS: `brew install jq`
  - Linux / WSL: `sudo apt-get install jq`

A build on a remote engine and a profile that sets `tool_ref` also need the
coreutils `timeout` ([A pinned `tool_ref`](devcontainer.md#a-pinned-tool_ref)
says which runs and why), and so do `make test` and `make coverage`:

- coreutils, for `timeout`
  - macOS: `brew install coreutils`, which installs it as `gtimeout`; either
    name is accepted
  - Linux / WSL: `sudo apt-get install -y coreutils`

Every target checks its own prerequisites and fails with the install command for
whatever is missing. What `make devcontainer-cli` installs, and where, is in the
runbook's [Prerequisites](environment-setup.md#prerequisites).

### The tool cache

A profile that sets `tool_ref` pins the `.devcontainer/` folder its container is
built from to a git ref on origin, as [Profiles](profiles.md#tool_ref)
describes. The ref is resolved against origin, and that folder is exported at the
resolved commit into a cache folder that the build then reads.

- `TOOL_CACHE_DIR`: `~/.devcontainer-tool`, set in
  `.devcontainer/remote-docker/config.env` and overridden by exporting it before
  the build. It must be an absolute path.
- `TOOL_RESOLVE_TIMEOUT`: `120` seconds, set and overridden the same way. It
  bounds the call that resolves the ref, and
  [A pinned `tool_ref`](devcontainer.md#a-pinned-tool_ref) says what a build does
  at the limit.
- The layout under it:
  - `origin.git` is a bare repository the commits are fetched into, never your
    checkout.
  - `export/<commit>/.devcontainer/` is one complete export of one commit.
- The commit is the key. A tag that moves resolves to a new commit and gets a
  new folder, and the old one stays. Nothing is cached by name, so a name never
  serves content that is not the commit it names. Origin is asked what the ref is
  on every resolve.
- An entry is verified every time it is used, against the tree of its commit:
  the bytes and the permission bits of every file, no file added and none
  missing, no link. The folder is built as root, so a changed or removed file is
  an error that names the file and the folder to delete, and an entry that is
  intact is not written again. What is fetched depends on the ref: for a tag or
  a branch only what the cache lacks, which is its commit or the oldest release
  this tool builds from, and for a commit, which only `DEV=1` allows, every branch
  and tag of origin on every resolve, since a commit cannot be asked for by name
  and has to be shown to be reached by one of them.
- An entry is written to `export/.partial-<commit>/` and renamed when it is
  whole, so it is complete or absent. A partial folder that a crash left is never
  used, and the next export of that commit deletes it.
- The folder is built as root, so the cache is private to the user who runs the
  build. A folder the resolver makes is for its owner alone whatever the umask
  is. The cache folder, `export` and `origin.git` are each refused, with the
  message naming the folder, when another user owns them or when their group or
  others may write them, and nothing is fetched into a folder that is refused.
  The fix is a folder this user owns, or `chmod go-w` on the one named.
- One resolve at a time uses a cache. It holds an exclusive lock on `.lock` in
  the cache folder while it fetches, exports or verifies, so two builds that
  start together do not write one partial folder: the second waits, then finds
  the entry the first made and verifies it. The wait is inside
  `TOOL_RESOLVE_TIMEOUT`, and a resolve that ends, however it ends, gives the
  lock back.
- An export holds the regular files under `.devcontainer/` and nothing else. A
  symlink, a submodule and any path outside that folder are refused.
- Nothing expires. To reclaim the space, delete `TOOL_CACHE_DIR`, and the next
  build fetches what it needs again.

## Secrets

`shell.env` carries identity and configuration (developer name, git
provider, proxy settings) and carries no credential.

- A build on every engine seeds it, transformed, into the container's workspace
  volume, fresh on every rebuild. On the gcp kind, whose container still
  bootstraps from its store when the seeded file is absent, `make push-secrets`
  publishes the same payload to that store; an EC2 and an azure build need no
  publish, because the seed is the copy their containers read.
- Every credential is a secret of the profile and is resolved from the
  developer's own machine, never stored in `shell.env`.

### Host credentials (hostcreds)

The credentials this repository pushes are the `secrets` of one profile
([profiles.md](profiles.md#secrets)): there is no second provider, no offline
store and no file on this machine that lists them. A profile holds names and
labels and never a value, and the value of each secret stays in the macOS
keychain until a push sends it.

- `make creds-init PROFILE=<name>` prompts once (getpass) for each keychain
  secret of the profile whose item does not exist yet, or exists with an empty
  password, and stores it through `security -i`, with the value on stdin. A
  missing item is added, and one with an empty password is updated, which is
  what `add-generic-password -U` is for, so the flag is given for that state and
  no other. Both are stored under the account the profile names for the secret,
  or under the secret's own name when it names none.
  - A read the keychain refuses for any reason but "not found", such as a locked
    keychain or an access prompt that was denied, does not say whether the item
    is there. The run stops with `reading <NAME> from the keychain failed
    (status N)` and stores nothing over that item, so the update never replaces
    a password the run could not read. The run stores each missing secret as it
    goes, so a secret it stored before it reached that item stays stored.
  - A profile that names no account finds an item by its service alone, so an
    empty item under another account is found and not the one the update
    reaches: the store adds a second item under the secret's own name. When the
    read that follows the store still answers with an empty password, the run
    stops with `<NAME> was stored, but the keychain still answers with an empty
    password` and names the `security delete-generic-password` that removes the
    item the read found. The read asks by service alone and does not choose
    between the two items, so should it return the new one, the run reports the
    secret as stored and the empty item is still there.
- A value is never accepted as a command-line argument, because an argument
  reaches the process table, where any other user on this machine can read it.
- `CREDS_INIT_ARGS='--stdin NAME'` feeds one value from stdin for automation.

- `make push-creds PROFILE=<name>` (run by a build as its last step, by
  `make up PROFILE=<name>` for a container that exists, and by hand) resolves
  every value the profile declares on the host and pushes it into the container.
  Each secret arrives as one `<NAME>.env` fragment under `~/.hostcreds/`, where
  shell startup sources it, so each credential is an environment variable and a
  value never reaches the process table. What else a push writes, and the order
  it works in, is [Pushing a profile](profiles.md#pushing-a-profile).
- A value the host cannot resolve fails the push, naming the item: there is no
  fallback to a local copy, and nothing is written to the container before every
  value is resolved, so a container is never shipped a subset of the profile.
- `make verify-container PROFILE=<name>` checks inside the container each item
  the profile declares, and `make profile-diff PROFILE=<name>` prints what a
  push would add, change and remove, by section and name, and changes nothing.

An `aws.export` session resolves through `aws configure export-credentials` on
the host, using the developer's already-valid AWS SSO session; the container
itself holds no AWS credential for this path.

#### Credential names and keychain items

- A credential name matches `[A-Z][A-Z0-9_]*`: an uppercase letter, then
  uppercase letters, digits or underscores.
- The name becomes both a shell variable the startup block exports and a
  `<NAME>.env` fragment filename, and the store directory is case-insensitive on
  macOS, where differently cased names would collide as filenames.
- Reserved names are refused however well-formed: `PATH`, `LD_PRELOAD`,
  `DYLD_INSERT_LIBRARIES`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and
  `AWS_SESSION_TOKEN`.
- A profile refuses two more, `GH_TOKEN` and `GITHUB_TOKEN`: they are variables
  `gh` reads in place of its own sign-in, so a secret with one of those names
  would override the accounts the profile signs `gh` in as.
- A name becomes a shell variable at startup, and one of these would silently
  shadow the real thing.

- The keychain item of a secret is read through
  `security find-generic-password -w -s <service>`, with `-a <account>` added
  only when the profile gave an `account`.
- The default `service` is `devcontainer/<project>/<NAME>`, where `<project>` is
  the project name this repository pins (`general-dev`) and not the name of the
  checkout folder, so one project's items cannot collide with another's without
  the operator choosing an explicit `service` label. An earlier release put the
  name of the folder there, so an item stored under another folder's name is
  not found: [Upgrading from before
  profiles](environment-setup.md#upgrading-from-before-profiles) says what to
  do.
- The account is asymmetric on purpose: storing (creds-init) always writes one,
  either the profile's or the credential's own `NAME` when it set none, because
  `add-generic-password` without `-a` fails on current macOS, while the read and
  the probe omit `-a` entirely when the profile sets none, since an empty
  account constraint matches a different item than no account constraint at all.
- An `aws.export` session reaches the container as the three standard AWS
  variables, plus the raw JSON document under `AWS_EXPORT_<PROFILE>`: the
  profile name upper-cased, every character outside letters and digits an
  underscore.

The provider keys the Claude providers read, both optional per provider:

- `ZAI_API_KEY` from the keychain: the `zai` provider's template runs
  `printenv ZAI_API_KEY` as its `apiKeyHelper`.
- `OPENROUTER_API_KEY` from the keychain: the `openrouter` provider's template
  runs `printenv OPENROUTER_API_KEY` as its `apiKeyHelper`.
- Each is a secret of the profile, needed only while `claude.provider` names its
  provider; with the variable absent the request fails instead of falling back.

#### Rotating a credential

`make creds-init PROFILE=<name>` asks only for an item that does not exist or
holds an empty password, and a push sends what the keychain holds, so a rotated
value reaches the container in this order:

1. Delete the old item: `security delete-generic-password -s <service>`, with
   `-a <account>` added when the profile gives the secret an `account`. The
   service is the profile's `service` label, or `devcontainer/general-dev/<NAME>`
   when it has none.
2. Store the new value: `make creds-init PROFILE=<name>`.
3. Send it: `make push-creds PROFILE=<name>`, then
   `make verify-container PROFILE=<name>`.

Running only the second and third steps changes nothing, since an item that
holds a password is reported as `already present`. The credential of a git
account rotates in the credential helper of this machine, and an `aws.export`
session in the SSO session (`aws sso login --profile <aws-profile>`); a push
sends either. The `gd-creds-rotate` skill does the three steps and checks each.

#### AWS session expiry

An `aws.export` fragment carries the session's `Expiration`, so its exports are
wrapped in a guard comparing that expiry against the wall clock.

- While the session is live the variables export normally, and past it nothing
  exports and one notice line goes to stderr when a shell opens,
  `notice: <NAME> expired; refresh with: make push-creds PROFILE=<name>`, naming
  the profile that was pushed.

#### The secrets scanner

- `make lint-secrets` (staged content by default, `RANGE=<a>..<b>` for a commit
  range) additionally compares every scanned line against the value of each
  keychain secret of every profile under `GD_PROFILES_DIR`, read live from this
  machine's keychain, so a real credential value is caught even when it matches
  no generic pattern.
- The report line `hostcreds values: <N> (<M> profiles)` says how many values
  and profiles were compared. When `GD_PROFILES_DIR` is not set, or is empty, no
  profile is read, the keychain is not asked and the line says `0 profiles`.
- A profile that is not valid, a profile whose secrets cannot be read as
  credentials, a folder of `profiles/` that holds a `profile.json` under a name
  the schema refuses (one that ends in `-claude`, one with an upper-case
  letter, a reserved one), and a profiles folder that cannot be read fail the
  scan, naming the profile, the folder or the variable and never a value.
- A declared secret whose keychain item cannot be read or is blank does not fail
  the scan, because a scan's availability must not depend on live credentials.
  It is skipped, and the report line names it:
  `hostcreds values: <N> (<M> profiles, <K> unavailable: <profile>/<NAME>)`.
  `make creds-init PROFILE=<name>` stores an item that is missing or holds an
  empty password, so the next scan compares against it.
- A resolved value never reaches stdout, stderr or the report: the finding names
  the credential, never the value.
- There is no ignore list and no suppression annotation.
- A finding in a commit range means the value is in history, and a later commit
  that deletes it leaves it in every commit before. Rotate the value first, at
  its issuer, so what was exposed stops being valid, and store and deliver the
  replacement with `make creds-init PROFILE=<name>` and
  `make push-creds PROFILE=<name>`.
- Then remove the value from the commits: `git rebase -i <before>` for commits
  that have not been shared, `git rebase -i --root` when the range is the whole
  history and there is no commit to rebase onto, or `git filter-repo` to rewrite
  a history that holds the value in many commits.
- Never push past the hook. The pre-push hook is what stops the value reaching
  the remote, and no flag or setting is the way around it; push once the range
  scans clean.

`AWS_PROFILE` selects the profile the aws CLI resolves credentials through on
the host-side cert publishing path: `certs.py`'s Parameter Store client takes no
profile argument, so `make cert-publish` passes the profile the way the aws CLI
reads it, and the CLI's own resolution, including an already-valid SSO session
for that profile, applies. It defaults to `default` when unset and is never set
by this repository.

### Certificate lifetimes

`.claude/plugins/devcontainer/scripts/devcontainer_config/certs.py` is the
single definition site for these three variables (E6-F1-S1-T1): every
`create_ca`, `issue_server` and `issue_client` call resolves its own lifetime
from the matching variable below, never a literal at the call site.

| Variable | Default | Defined in |
|---|---|---|
| `CERT_CA_DAYS` | `3650` | `certs.py`, read by `create_ca` |
| `CERT_SERVER_DAYS` | `365` | `certs.py`, read by `issue_server` |
| `CERT_CLIENT_DAYS` | `90` | `certs.py`, read by `issue_client` |

- Each of the three is optional: the default above applies whenever it is unset.
- When set, the value must be a positive whole number of days.
- `certs.py` rejects a non-integer value (exit naming the variable, "is not an
  integer") or a value that is zero or negative ("must be a positive integer")
  rather than silently falling back to the default or to an unbounded lifetime.

### Certificate expiry warning

`CERT_WARN_DAYS` (E6-F1-S1-T2) governs `make cert-status`'s warning window, read
in exactly one place, `certs._resolve_cert_warn_days`, and threaded from there
into every `certs.classify` call the report makes, never a second literal `14`
anywhere else in `certs.py`.

- `CERT_WARN_DAYS`
  - Default: `14`
  - Defined in: `certs.py`, read by `_resolve_cert_warn_days` for
    `make cert-status`

- `CERT_WARN_DAYS` is optional; the default of `14` applies whenever it is
  unset.
- When set, it must be a non-negative whole number of days: `certs.py` rejects a
  non-integer value or a negative value, naming the variable, its value and the
  expected form, before any line of the report is rendered, the identical
  fail-fast rule the three lifetime variables above follow.

- `make cert-status`'s exit code is deliberately three-valued: `0` when every
  certificate is outside the warning window, `0` with a `RENEW` line naming the
  `gd-cert-lifecycle INSTANCE=<name>` invocation that reissues it when a
  certificate is inside the window but not yet expired, and `1` when any
  certificate has already expired.
- A `RENEW` that failed the build would train the operator to ignore it, and a
  certificate with days left on it still works; only an already-expired
  certificate is a build-breaking failure.
- An unreadable or unparsable certificate file is reported by naming the path
  and the parse failure, never silently classified as `expired`, because that
  would send the operator to reissue material that may be perfectly valid.
- `make cert-status` reports the `ca` and `client` roles it finds locally under
  `certs.DEFAULT_CERTS_ROOT`/`instances.certs_root()`'s certificate-directory
  root (`$DOCKER_CONFIG/certs/<instance>/`, or `~/.docker/certs/<instance>/`
  when `DOCKER_CONFIG` is unset; see the "Instances" section's `DOCKER_CONFIG`
  entry below).
- The server certificate is never reported because it is never persisted to that
  path in the first place; `certs.issue_server` generates it into a temporary
  directory it removes before returning, handing the material back as PEM text
  instead (see the certificate-storage paragraph below for the full rule).

`certs.py` shells out to the `openssl` binary on `PATH` for every operation
above and requires OpenSSL 3.0 or later.

- Signing a certificate passes `x509 -req -copy_extensions copy`, a flag OpenSSL
  added in 3.0 and that LibreSSL, including the `/usr/bin/openssl` macOS ships
  by default, does not implement (`unknown option -copy_extensions`).
- On macOS, `brew install openssl` installs the `openssl@3` keg; add
  `$(brew --prefix openssl@3)/bin` to the FRONT of `PATH` in the shell profile
  rather than relying on the Homebrew prefix's own `bin` directory already being
  ahead of `/usr/bin` (Homebrew does not guarantee `openssl@3` is symlinked into
  that shared prefix on every install), then confirm `openssl version` reports
  `OpenSSL 3.x`, not `LibreSSL`.
- On Linux/WSL, most current distributions' `apt-get install openssl` already
  satisfies the floor.
- The `gd-env-setup-local` skill checks this alongside the other host tools, and
  `certs/SKILL.md`'s `## Failure semantics` documents the failure this produces
  when the requirement is unmet.

The certificate authority and client material these variables govern is never
stored in this repository: it lives outside the checkout entirely, under
`certs.DEFAULT_CERTS_ROOT`/`instances.certs_root()`'s `<instance>/` directory
(`$DOCKER_CONFIG/certs/<instance>/`, or `~/.docker/certs/<instance>/` when
`DOCKER_CONFIG` is unset; the rule 5.5), the same "outside the repository, not
merely ignored" rule this document's other private files (`shell.env`,
`devcontainer-environment-variables.json`) follow for a different reason
higher up in this file.

- The server key and certificate are never persisted under that path:
  `certs.issue_server` generates both inside a `tempfile.TemporaryDirectory` at
  modes `0600` and `0644` respectively and removes that directory before
  returning, handing them back as PEM text for the caller to publish directly
  (`certs/SKILL.md`'s `## Material` states the same rule).

### Transport

`.claude/plugins/devcontainer/scripts/devcontainer_config/transport.py`
(E6-F2-S1-T1) is the SSM port forward manager: it builds the
`aws ssm start-session --document-name AWS-StartPortForwardingSession` argument
vector that carries the docker API (no SSH element anywhere in it), allocates
the local end of that forward, and detects when it is ready by waiting for the
session process to report its port opened and then confirming it with a
connection to the local port, rather than waiting a fixed amount of time.

- E6-F2-S1-T2 adds this module's other half: creating or updating the
  per-instance docker context that carries the TLS material
  (`transport.ensure_context`) and completing the `docker version` handshake
  that proves the whole path works (`transport.handshake`), translating a
  handshake failure into the SAN requirement or a connection diagnosis
  (`transport.diagnose_handshake_failure`) rather than a bare, opaque TLS error;
  see `docs/devcontainer.md`'s "Transport" section.
- `.claude/plugins/devcontainer/scripts/devcontainer_config/hostprobe.py`
  (E1-F3-S1-T1) is the docker-handshake probe `gd-instance-list`,
  `gd-env-setup-local` and `gd-env-setup-remote` share for their own, simpler
  "does the engine answer" check.

`DEVCONTAINER_TRANSPORT` guards the transport `make connect-start` opens.

- There are four transports, so the guard has four accepted values: `ssm`, the
  SSM port forward to an EC2 instance; `ssh`, the managed `ssh -N -L` forward to
  a generic SSH engine (an instance whose `remote-instances/<name>/engine.json`
  manifest declares it); `relay`, the azure relay forward to an azure engine
  (whose relay address record the deploy writes); and `iap`, the gcp IAP tunnel
  forward to a gcp engine (whose engine address record the deploy writes).
- A value outside that set is refused by name rather than silently redirected.

It has two readers, and they dispatch differently by design.

- The Makefile's `connect-start` recipe resolves the instance first and reads
  the engine's kind off the address block resolution exports (`rd_engine_kind`
  in lib.sh, the one predicate every kind-aware target reads), so an `ssh`
  engine routes to the `devcontainer_config.transport_ssh` forward, an `azure`
  engine to the `devcontainer_config.transport_azure` relay forward, a `gcp`
  engine to the `devcontainer_config.transport_gcp` IAP tunnel forward, and an
  `ec2` engine to the ssm forward whether or not the variable is set.
- The variable is a guard around that dispatch, never the selector: unset, the
  kind alone decides, which is why an operator naming an ssh engine never sets
  it; set, the value must agree with the kind: an explicit `ssm` behind an ssh
  engine or an azure engine or a gcp engine, an explicit `ssh` behind an ec2
  engine or an azure engine or a gcp engine, an explicit `relay` behind an ssh
  engine or an ec2 engine or a gcp engine, or an explicit `iap` behind any
  engine but a gcp one, is refused by name as the conflict it is.
- `transport.py`'s `resolve_transport`, which the ssm module's own `connect`
  subcommand calls, still accepts only `ssm`: the ssm transport remains opt-in
  there, and the `ssh` value never reaches that reader, because it routes to
  `devcontainer_config.transport_ssh`, which declares no selector of its own.
- Any other non-empty value exits non-zero before any transport starts, printing
  an `ERROR:` line to stderr naming the variable, the offending value and the
  accepted values. No branch silently defaults.

The one value the two readers do not agree on is the empty string.

- The Makefile's `${DEVCONTAINER_TRANSPORT:-}` substitution treats a
  set-but-empty value the same as unset and dispatches on engine kind, while
  `resolve_transport`'s `os.environ.get` returns the empty string itself rather
  than the default, which is not in the accepted set, so it raises
  `TransportError` naming the empty value.
- Setting the variable to an explicit empty string is not a supported way to
  state the guard; leave it unset instead.

- `DOCKER_TLS_PORT`
  - Default: `2376`
  - Defined in: `transport.py`, read by `build_start_session_argv`
- `SSM_FORWARD_TIMEOUT`
  - Default: `30`
  - Defined in: `transport.py`, read by `wait_ready` and `stop_forward`
- `MATERIAL_INSTALL_TIMEOUT`
  - Default: `300`
  - Defined in: `transport.py`, read by `install_material` for the instance-side
    fetch and daemon start
- `PORT_PROBE_TIMEOUT`
  - Default: `2`
  - Defined in: `transport.py`, read by `_port_has_live_listener` for the
    loopback connect that decides whether a recorded port is genuinely occupied
- `DOCKER_HANDSHAKE_TIMEOUT`
  - Default: `30`
  - Defined in: `hostprobe.py`'s `read_positive_seconds`, the one place its
    name, default and validation are declared; `transport.py`'s `handshake`
    (E6-F2-S1-T2) calls the same function rather than declaring its own copy
- `SSH_FORWARD_TIMEOUT`
  - Default: `30`
  - Defined in: `hostprobe.py`'s `read_positive_seconds`, the same shared
    reader; `transport_ssh.py`'s `wait_ready` bounds by it how long the local
    end of the `ssh -N -L` forward may take to accept a connection
- `DEVCONTAINER_TRANSPORT`
  - Default: (unset)
  - Defined in: guard on `make connect-start`'s transport dispatch; the
    Makefile's `connect-start` recipe dispatches on the resolved engine's kind
    first -- `ssh` (the `devcontainer_config.transport_ssh` forward to an SSH
    engine), `relay` (the `devcontainer_config.transport_azure` relay forward to
    an azure engine), `iap` (the `devcontainer_config.transport_gcp` IAP tunnel
    forward to a gcp engine) or `ssm` (the SSM forward to an EC2 instance, which
    `transport.py`'s `resolve_transport` also gates for the module's own
    `connect` subcommand) -- and the variable, when set, must agree with the
    kind or the run is refused naming the conflict; any other value is rejected
    by name
- `AZURE_MATERIAL_INSTALL_TIMEOUT`
  - Default: `900`
  - Defined in: `transport_azure.py`, read by `install_material` for the azure
    VM's cloud-init wait, vault fetch and daemon start
- `AZURE_AGENT_READY_TIMEOUT`
  - Default: `300`
  - Defined in: `transport_azure.py`, read by `wait_agent_ready` for the bounded
    power-plus-VM-agent poll that `make cert-install` (azure) and
    `make instance-start` (azure) drive
- `AZURE_LISTENER_START_TIMEOUT`
  - Default: `240`
  - Defined in: `transport_azure.py`, read by `start_listener` for the
    synchronous `az vm run-command invoke` that starts the VM-side relay
    listener before a forward opens
- `GD_RELAY_IDLE_TIMEOUT_SECONDS`
  - Default: `900` on the VM
  - Defined in: VM-side: read by the relay listener unit on the azure VM
    (`gd-relay-listener.py`'s `parse_idle_timeout`), never by anything on this
    laptop; it is the idle self-stop deadline after which the listener stops its
    own unit, because azure bills listener-hours while a hybrid connection has a
    connected listener. `0` disables the self-stop entirely
- `GCP_TUNNEL_CONNECT_TIMEOUT`
  - Default: `60`
  - Defined in: `transport_gcp.py`, read by its readiness poll for how long the
    local end of the `gcloud compute start-iap-tunnel` forward may take to
    accept a connection
- `GCP_MATERIAL_APPLY_TIMEOUT`
  - Default: `900`
  - Defined in: `transport_gcp.py`, read by its boot-applied apply wait for how
    long the VM's startup script may take to fetch, checksum-compare and apply
    freshly published TLS material
- `GCP_PROVISIONED_TIMEOUT`
  - Default: `300`
  - Defined in: `transport_gcp.py`, read by its provisioning wait for how long
    the VM may take to report the `general-dev/provisioned` guest attribute
    after a start

- `DOCKER_TLS_PORT` is the port the rootless docker daemon on the instance
  listens on, `127.0.0.1`-only, behind a security group with zero ingress rules;
  `transport.py` reads it in exactly one place and never hardcodes `2376` at any
  call site.
- The local end of the forward is a different, per-instance port: allocated and
  recorded in the instance's docker context endpoint (never a fixed number),
  reused across reconnects when that context already exists.
- `SSM_FORWARD_TIMEOUT` has two readers, and raising it affects both.
  - `transport.wait_ready` bounds by it how long it waits for the session
    process to announce the port opened and then confirm that with a connection
    attempt, naming the instance, the port and this variable before raising.
  - `transport.stop_forward` separately bounds by the same variable the grace
    period it gives the session process to exit cleanly after asking it to
    terminate, before escalating to a kill.
- `DOCKER_HANDSHAKE_TIMEOUT` is read by two callers that each bound a different
  `docker version` call, but through one shared reader.
  - `hostprobe.read_positive_seconds` is the single place this variable's name,
    the `30` default and the finite/positive validation are declared
    (AC-FUNC-007), and both `hostprobe.py`'s `probe_docker` handshake check (one
    single `docker version` call) and `transport.py`'s `handshake` (E6-F2-S1-T2,
    which retries its own `docker version` call against a context it may have
    just created, until it answers or this deadline passes) call that same
    function rather than either declaring its own copy of the variable or its
    default.
  - `transport.py`'s own `_positive_seconds_from_env` wraps
    `read_positive_seconds`'s `HostProbeError` in its own `TransportError`
    naming the variable, its offending value and the default, so a caller of
    `transport.py` never needs to catch an exception type owned by
    `hostprobe.py`; both `_forward_timeout_seconds` (`SSM_FORWARD_TIMEOUT`) and
    `_handshake_timeout_seconds` (`DOCKER_HANDSHAKE_TIMEOUT`) call that one wrap
    rather than each declaring its own.
  - Naming the context, the local port and this variable together is a different
    error, `DockerHandshakeTimeoutError`, which `transport.handshake` raises
    instead, only once the retried `docker version` call itself either never
    answers before the deadline or answers with no budget left for the rootless
    probe that follows it, since `handshake` already knows the context and the
    port at that point, which the timeout reader itself never does.
- `SSH_FORWARD_TIMEOUT` is the ssh transport's counterpart of
  `SSM_FORWARD_TIMEOUT`.
  - `devcontainer_config.transport_ssh`'s `wait_ready` bounds by it how long it
    waits for the local end of the `ssh -N -L` forward to accept a connection
    (readiness always being a real connection attempt, never the elapsed time),
    naming the instance, the endpoint, the port and this variable before
    raising.
  - The ssh child's own teardown reuses `transport.stop_forward`, so the grace
    period that function grants the child before escalating to a kill is still
    bounded by `SSM_FORWARD_TIMEOUT`, exactly as for the ssm transport's own
    child.
- The azure transport's three bounds follow the same rule.
  - `AZURE_MATERIAL_INSTALL_TIMEOUT` bounds how long the VM may take to pull its
    published material and start its daemon.
  - `AZURE_AGENT_READY_TIMEOUT` bounds the readiness poll that waits for a
    freshly started azure VM to report `PowerState/running` with its VM agent
    `Ready` before an install or a start reports done (the azure counterpart of
    the EC2 path's running-then-SSM-Online wait).
  - `AZURE_LISTENER_START_TIMEOUT` bounds the connect-time start of the VM-side
    listener itself: the VM dials out to the relay, its listener unit stops when
    idle so the relay accrues listener-hours only while work is happening, and a
    forward's reopen therefore runs one synchronous run-command that starts the
    unit and waits for it to report active before binding the local port,
    because a listener not yet running answers a docker call with a 404
    no-listener refusal.
  - All three are read through the same shared positive-seconds reader, each
    naming the variable and its offending value when set to something unusable.
- `GD_RELAY_IDLE_TIMEOUT_SECONDS` is the idle self-stop deadline itself, and it
  is a VM-side variable: the listener unit on the azure VM reads it (`0`
  disables the self-stop entirely), and nothing in this repository's host-side
  code ever does.
- The gcp transport's three bounds follow the same rule.
  - `GCP_TUNNEL_CONNECT_TIMEOUT` bounds how long the local end of the IAP tunnel
    may take to accept a connection (the `SSH_FORWARD_TIMEOUT` counterpart for
    the `gcloud compute start-iap-tunnel` child).
  - `GCP_MATERIAL_APPLY_TIMEOUT` bounds how long the VM's startup script may
    take to apply freshly published TLS material, applied only when the fetched
    checksum drifts from the `general-dev/tls-checksum` guest attribute.
  - `GCP_PROVISIONED_TIMEOUT` bounds how long a freshly started gcp VM may take
    to report the `general-dev/provisioned` marker its startup script writes
    (the azure agent-ready wait's counterpart).
  - All three are read through the same shared positive-seconds reader, each
    naming the variable and its offending value when set to something unusable.

All fourteen variables, `DOCKER_TLS_PORT`, `SSM_FORWARD_TIMEOUT`,
`MATERIAL_INSTALL_TIMEOUT`, `PORT_PROBE_TIMEOUT`, `DOCKER_HANDSHAKE_TIMEOUT`,
`DEVCONTAINER_TRANSPORT`, `SSH_FORWARD_TIMEOUT`,
`AZURE_MATERIAL_INSTALL_TIMEOUT`, `AZURE_AGENT_READY_TIMEOUT`,
`AZURE_LISTENER_START_TIMEOUT`, `GD_RELAY_IDLE_TIMEOUT_SECONDS`,
`GCP_TUNNEL_CONNECT_TIMEOUT`, `GCP_MATERIAL_APPLY_TIMEOUT` and
`GCP_PROVISIONED_TIMEOUT`, are optional.

- `DOCKER_TLS_PORT`, `SSM_FORWARD_TIMEOUT`, `MATERIAL_INSTALL_TIMEOUT`,
  `PORT_PROBE_TIMEOUT`, `DOCKER_HANDSHAKE_TIMEOUT`, `SSH_FORWARD_TIMEOUT`,
  `AZURE_MATERIAL_INSTALL_TIMEOUT`, `AZURE_AGENT_READY_TIMEOUT`,
  `AZURE_LISTENER_START_TIMEOUT`, `GCP_TUNNEL_CONNECT_TIMEOUT`,
  `GCP_MATERIAL_APPLY_TIMEOUT` and `GCP_PROVISIONED_TIMEOUT` are read by code on
  this laptop today: each default above applies whenever the variable is unset,
  and each reader rejects a non-numeric or non-positive value naming the
  variable and its value rather than silently falling back to the default.
- `DEVCONTAINER_TRANSPORT`'s readers apply the same fail-fast rule to every
  non-empty value other than `ssm`: the Makefile's `connect-start` recipe
  rejects it by name, and `transport.py`'s `resolve_transport` rejects
  everything but `ssm`; the values the Makefile additionally accepts, `ssh`,
  `relay` and `iap`, never reach that reader, since each routes to its own
  module (`devcontainer_config.transport_ssh`, `transport_azure`,
  `transport_gcp`).
- The one value they disagree on otherwise, the empty string, is documented
  above.

### State bucket name components

`remote-instances/root.hcl`'s `state_bucket_name` local composes each instance's
Terraform state bucket name from the instance's own name,
`basename(path_relative_to_include())`, the including directory under
`remote-instances/`, plus the region in `REMOTE_AWS_REGION`, the AWS account,
and a committed suffix.

- The instance name is derived, never typed, so the bucket cannot disagree with
  the directory it belongs to.
- `tests/test_state_bucket_name.py` pins the composition and the committed
  suffix the same way `root.hcl` declares them.

### State store name components

The azure kind's state store (one storage account per instance, in one dedicated
`rg-<instance>-state` resource group) composes its name from
`remote-instances/root-azure.hcl`'s own two declarations, the name template and
the committed suffix, the same declaration shape the bucket above uses.

- Azure's law for a storage account name is narrower than an instance name: 3 to
  24 lowercase alphanumeric characters, globally unique.
- `devcontainer_config.state_store` sanitizes the instance component
  (lowercased, stripped to alphanumerics, capped) and makes the composition
  collision-proof with a deterministic digest of the four components (the
  instance name, the location, the subscription, the suffix) rather than a
  random value, so a fresh clone composes the same name and finds the account an
  earlier bootstrap provisioned instead of minting an orphaned second one.
- Because Terragrunt's configuration language has no hash function to re-derive
  that digest, the composed names travel to the backend through one side-car,
  `remote-instances/<instance>/.state-store.json`, written before any Terragrunt
  command runs and read by `root-azure.hcl`'s remote_state block: one naming
  authority, one handoff file.
- `tests/test_state_store.py` pins the composition, the sanitization and the
  24-character law the way the root declares them.

### The gcp state bucket name components

The gcp kind's state store (one GCS bucket per instance, in the project the
deployment targets) composes its name from `remote-instances/root-gcp.hcl`'s own
two declarations, the name template and the committed suffix (`q4m7zk`), the
same declaration shape the other two roots carry.

- The template is `gdstate-<instance>`; the composition runs the instance
  component through the one sanitizer the gcp kind's derived names go through
  (the same RFC1035 form that named the VM) and disambiguates it with a
  deterministic digest of the four components joined with `|` (the raw instance
  name, the zone, the project, the suffix), so the same instance deployed in two
  zones or two projects never shares a bucket and a fresh clone composes the
  same name an earlier ensure provisioned.
- The digest is why the side-car exists here too: Terragrunt's configuration
  language has no sha256 to re-derive it, so
  `devcontainer_config.state_store_gcp` writes the one composed bucket name into
  the same `remote-instances/<instance>/.state-store.json` handoff file before
  any Terragrunt command runs, and `root-gcp.hcl`'s remote_state block reads
  that side-car rather than recomposing the name.
- The ensure is the bootstrap: the gcs backend has no `--backend-bootstrap`
  form, so the Terragrunt-driving make targets run the ensure first, probing
  before it creates the bucket with uniform bucket-level access.
- `tests/test_state_store_gcp.py` pins the composition, the sanitization and the
  committed suffix the way the root declares them.

### Repository slug derivation

`devcontainer_config.repo.repo_slug` derives the repo-slug component of a docker
context name (the `<repo-slug>-<name>` pattern the docker context item of
`remote-instances/README.md`'s artifacts list documents) from
`git config --get remote.origin.url`, applying a
`basename()`-plus-`trimsuffix(".git")` transform to that URL.

- The read is bounded, for readers of the variable, by
  `REPO_SLUG_GIT_TIMEOUT_SECONDS`, resolved through `hostprobe.py`'s
  `read_positive_seconds`, the same shared reader `transport.py` uses for
  `DOCKER_HANDSHAKE_TIMEOUT`.
- `read_positive_seconds` rejects a non-numeric or non-positive value by name
  rather than silently falling back to the default, and `repo.repo_slug` reads a
  `10` second default for that git-remote read.

- `REPO_SLUG_GIT_TIMEOUT_SECONDS`
  - Default: `10`
  - Defined in: Resolved through `hostprobe.py`'s `read_positive_seconds`; read
    by `devcontainer_config.repo.repo_slug`

`read_positive_seconds` applies the same fail-fast rule
`DOCKER_HANDSHAKE_TIMEOUT`'s reader applies to every reader of
`REPO_SLUG_GIT_TIMEOUT_SECONDS`: it rejects a non-numeric or non-positive value
by name rather than silently falling back to the default.

### Unpushed-work guard

`devcontainer_config.workspace_guard` is the guard that a clean, a rebuild and
`make check PROFILE=<name>` run in the container. It reads its settings from its
own environment, which holds what the container has set and, from `docker exec`,
only the variables the starting command hands it, so each one is listed in
`workspace_guard.SETTING_ENV_VARS`.
[Guarding unpushed work](devcontainer.md#guarding-unpushed-work) says what each
does.

- `WORKSPACE_GUARD_GIT_TIMEOUT_SECONDS`
  - Default: `DEFAULT_GIT_TIMEOUT_SECONDS`
  - Defined in: `workspace_guard.py`, read by `workspace_guard.settings_from`
- `WORKSPACE_GUARD_REPORT_LIMIT`
  - Default: `DEFAULT_REPORT_LIMIT`
  - Defined in: `workspace_guard.py`, read by `workspace_guard.settings_from`

### Instances

`.claude/plugins/devcontainer/scripts/devcontainer_config/instances.py` is the
single module that turns an instance name into every artifact spec Section 9's
addressing table names (the Terragrunt directory, the state key, the docker
context, the Parameter Store prefix, the certificate directory, the recorded EC2
instance id, and the recorded forwarded port) and the single module that decides
which instance a command means. The prefix names the store paths the certs
feature publishes, the destroy cleanup deletes and the legacy-entry removal
addresses; the resolver block of an instance no longer prints it, since its
shell consumers are gone with the shell.env store.

- `resolve-instance` is its entry point
  (`PYTHONPATH=.claude/plugins/devcontainer/scripts:packages/gd-kit/src python3
  -m devcontainer_config.cli resolve-instance`): it prints the resolved name and
  the statically derivable half of the addressing block, everything except the
  forwarded port, which needs a real docker context, as one `KEY=value` line per
  artifact on stdout, so the shell layer reads values rather than re-deriving
  them.
- It prints nothing to stdout and exits 1 with the operator-facing text on
  stderr on any resolution failure.

The certificate-directory entry honors `DOCKER_CONFIG`, the real docker CLI's
own variable for relocating its configuration home, so an operator who has moved
it also gets certificate material addressed under the same, moved location:

- `DOCKER_CONFIG`
  - Default: Unset (`~/.docker`)
  - Governs: `instances.certs_dir`'s (and `certs.DEFAULT_CERTS_ROOT`'s)
    certificate-directory root: an absolute directory path. When set,
    certificates are addressed and written under `$DOCKER_CONFIG/certs/<name>/`
    instead of `~/.docker/certs/<name>/`. Read only; never set by this
    repository.
- `INSTANCE`
  - Default: Unset
  - Governs: `instances.resolve`'s first resolution step: the instance name to
    select this call, read directly from the process environment. Optional. When
    set, must pass `instances.validate_name`: a non-empty path segment of
    letters, digits, hyphens and underscores only, at most
    `instances.MAX_INSTANCE_NAME_LENGTH` (63) characters. Otherwise resolution
    fails, naming the value and the rule it broke.
- `DEFAULT_REMOTE_INSTANCE`
  - Default: Unset
  - Governs: `instances.resolve`'s second resolution step, read directly from
    the process environment when `INSTANCE` is unset. Optional; has no entry in
    `shell.env.example`. Same format as `INSTANCE`: a non-empty path segment of
    at most `instances.MAX_INSTANCE_NAME_LENGTH` (63) characters.
- `ENGINE`
  - Default: Unset
  - Governs: Addresses one engine explicitly instead of following the
    machine-wide active docker context: `local` names this machine's engine
    (the local docker context; see "The local docker context" above), any
    other value must name an instance directory
    under `remote-instances/`, and every docker call the run makes is aimed at
    that engine's context without any `docker context use`. Read by the Makefile
    (exported to its recipes when set) and by `lib.sh`'s `rd_engine_context`,
    which derives the context through `instances.docker_context` and fails fast
    when the value names nothing this repository can address. Both
    `ENGINE=x make <target>` and `make <target> ENGINE=x` reach it. The three
    context switchers (`make local`, `make disconnect`, `make remote`) refuse
    under it. See `docs/environment-setup.md`'s "Working with several engines at
    once".

The block `resolve-instance` prints is resolver output, not a set of variables
to set: nothing under `ENGINE_`, and no `KIND`, is ever read back from the
environment.

- For an EC2 instance the block carries `INSTANCE`, `TERRAGRUNT_DIR`,
  `STATE_KEY`, `DOCKER_CONTEXT` and `CERTS_DIR`: no Parameter Store prefix,
  because no shell consumer of one remains (the shell.env store it addressed
  is retired; the TLS material the certs feature publishes composes its own
  paths from the same root).
- For an SSH engine the Terragrunt and state-key entries do not
  exist, and the block instead carries `KIND=ssh` plus the manifest's validated
  values as `ENGINE_HOST`, `ENGINE_PORT`, `ENGINE_USER` and
  `ENGINE_DOCKER_ADDR`, and the composed `ENGINE_ENDPOINT`.
- For an azure engine the state-key entry does not exist
  (its deployment state lives behind the shared azure layer), and the block is
  `INSTANCE`, `KIND=azure`, `TERRAGRUNT_DIR`,
  `DOCKER_CONTEXT` and `CERTS_DIR`: the Terragrunt, context and certificate
  entries the EC2 block carries, without the one that names nothing this kind
  addresses.
- A gcp engine prints the identical five-key shape with `KIND=gcp`: its
  deployment state lives behind the gcs backend, and the gcp specifics
  (instance name, zone, project, region, secrets prefix, state bucket) live in
  the engine address record below rather than in the resolver block.
- The `ENGINE_` prefix is what lets the shell layer's export loop consume every
  line generically, and `KIND` is what `lib.sh`'s `rd_engine_kind` reads to tell
  the kinds apart downstream (`connect-start`'s dispatch, the kind refusals, the
  ssh delivery in `push-secrets.sh`).
- The one ssh-transport value an operator sets, `SSH_FORWARD_TIMEOUT`, is tabled
  in the Transport section above.

`DEFAULT_REMOTE_INSTANCE` is the second step of the instance-resolution order,
evaluated once per resolution by `instances.resolve`:

1. `INSTANCE` in the process environment. Every remote make target accepts it
   (`make <target> INSTANCE=<name>`, or `INSTANCE=<name> make <target>`, both
   spellings travel to the recipes); outside make, set it directly in the
   environment the resolver runs in: `INSTANCE=<name>
   PYTHONPATH=.claude/plugins/devcontainer/scripts:packages/gd-kit/src python3
   -m devcontainer_config.cli resolve-instance`.
2. `DEFAULT_REMOTE_INSTANCE` from `shell.env`.
3. The sole directory under `remote-instances/`, when exactly one is configured.
4. Otherwise: failure.

Both `INSTANCE` and `DEFAULT_REMOTE_INSTANCE` are read directly from the process
environment by `instances.resolve`, the identical convention
`transport.resolve_transport` already establishes for `DEVCONTAINER_TRANSPORT`
above rather than an injected mapping. Three edge cases each produce their own
distinct outcome instead of folding into one failure:

- `INSTANCE` naming no directory under `remote-instances/` fails, listing every
  instance actually configured.
- `INSTANCE` set while the local backend is active is a warning on stderr, not
  an error: the value names nothing on that backend and is simply unused, so
  nothing is resolved and nothing fails.
  - This outcome is gated on `resolve-instance`'s own `--local-backend-active`
    flag (there is no other caller of `instances.resolve` yet): passing
    `INSTANCE=<name> ... resolve-instance` alone still resolves against
    `remote-instances/` and fails if `<name>` names no directory there; passing
    `INSTANCE=<name> ... resolve-instance --local-backend-active` is what
    produces the warning.
  - A future caller that already knows the active backend (the Makefile) passes
    `local_backend_active=True` to `instances.resolve` directly instead of
    through this flag.
- An empty (or absent) `remote-instances/` directory on a remote backend fails,
  directing the operator to `gd-env-setup-remote`.

- Ambiguity, meaning more than one instance configured while neither selector
  chose one, fails naming every configured instance and both remedies,
  `make <target> INSTANCE=<name>` and `DEFAULT_REMOTE_INSTANCE='<name>'` in
  `shell.env`, with no partial work: resolution happens before any docker or AWS
  call.

`DEFAULT_REMOTE_INSTANCE` has no default and no entry in `shell.env.example`:
unset, it is simply the second resolution step producing nothing, and resolution
proceeds to the third. A developer who wants one instance to be their implicit
default sets it in their own `shell.env`.

- The one artifact in this section that is a *state* file rather than a pure
  derivation is the recorded EC2 instance id: an `instance-id` file inside the
  instance's certificate directory (`instances.certs_dir(name)`, so
  `$DOCKER_CONFIG/certs/<name>/instance-id`, or
  `~/.docker/certs/<name>/instance-id` when `DOCKER_CONFIG` is unset).
- `make instance-link INSTANCE=<name> INSTANCE_ID=<id>` writes it, the only
  deliberate writer; `make instance-deploy` records the applied id there
  automatically at apply time; and every remote target's resolver reads it, so
  the id travels with the instance it names instead of in a variable set by
  hand.
- `make instance-destroy` removes the whole certificate directory, id file
  included, so a retired instance cannot leave a stale id behind to misdirect a
  power or status operation.

The azure kind's sibling record lives in that same directory beside it:
`engine-address.json` (`$DOCKER_CONFIG/certs/<name>/engine-address.json`, or
`~/.docker/certs/<name>/engine-address.json` when `DOCKER_CONFIG` is unset), the
relay address record the deploy writes once the relay's hybrid connection and
its local forward endpoint are known, read from the Terragrunt outputs at apply
time and never composed by hand.

- It carries the values the azure surfaces address the engine through: the relay
  namespace, the hybrid connection, the VM's name and resource id, the resource
  group, the Key Vault's name and URI, and the location.
- `make instance-deploy` is its single writer (an apply that produces no usable
  output for a key refuses rather than recording a partial record), the relay
  transport and the vault-reading surfaces are its readers, and
  `make instance-destroy` removes it with the rest of the certificate directory,
  so a retired azure engine leaves no address a later run could dial by mistake.

A gcp engine's record has the same filename, the same single writer, the same
readers-and-destroy discipline and the gcp kind's own keys, written from the
module outputs the gcp branch of the deploy reads: the instance name, the zone,
the project id, the region, the secrets prefix and the state bucket.

- The IAP tunnel dials the instance name in the zone and project; the secret
  publication and payload flows compose their five secret ids from the prefix;
  the state-store ensure reads the project (and the record's region is where the
  bucket lives).
- Every accessor that reads one of those keys validates its shape on the way
  out, so a malformed record fails at the read naming the key, the file and the
  deploy that rewrites it, rather than surfacing as a bad gcloud argument later.

### How shell.env and the git credential travel

- Every build seeds `shell.env`, transformed, into the container's workspace
  volume ([Creating the container](devcontainer.md#creating-the-container)),
  so editing it is enough on every engine, no separate step to remember.
- On the gcp kind, `build` and `rebuild` also publish `shell.env`
  to its store themselves when it is newer than the stored copy, so the
  container's postCreate bootstrap finds the current file.
- The container's **git credential** does not come from `shell.env`. It is
  copied from the credential helper already working on your machine by
  `make push-creds PROFILE=<name>`, which a build runs as its last step: one
  credential for each account the profile names.
- `CREDENTIAL_HELPER_TIMEOUT`: `120` seconds, set in
  `.devcontainer/remote-docker/config.env` and overridden by exporting it before
  the build. It bounds each ask of the credential helper of this machine for the
  credential of origin, and [Creating the
  container](devcontainer.md#creating-the-container) says which builds ask and
  what a build does at the limit.
