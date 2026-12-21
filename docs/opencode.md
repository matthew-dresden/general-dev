# opencode in the container

What opencode is here, which providers and MCP servers the committed config
ships, how the agent harness is generated, how credentials stay alive, and how a
new operator reaches a working session without a key ever being committed.

- This page documents the shipped surface only: every value it names lives in
  [.devcontainer/opencode.json](../.devcontainer/opencode.json) or
  [.devcontainer/opencode/](../.devcontainer/opencode/), and the wrapper
  environment variables are documented in
  [shell.env.example](../shell.env.example)'s "Model provider MCP wrapper
  values" section.

## What this configures

`configure_opencode` in
[.devcontainer/.devcontainer.postcreate.sh](../.devcontainer/.devcontainer.postcreate.sh)
installs opencode generically and resolves one neutral, committed config into
the per-user one:

- `npm install --global @opencode/cli@latest` runs as the container user, which
  installs the latest opencode 2 release (the 2.x line is published under that
  name, and the package the container installed before stops at 1.x), with
  `g-whiz` installed beside it for the gcp MCP server. The binary is still
  `opencode`, and `opencode --version` must run or the build stops.
- `~/.config/opencode/opencode.json` is written from the committed config in one
  `jq` pass: the `${WORK_DIR}` placeholder in the MCP wrapper commands becomes
  the real workspace root, and `enabled_providers` plus the `model` /
  `small_model` pair follow the toggle matrix below.
- The installed bytes are compared against the resolved bytes with `cmp`, so
  truncation or drift between resolution and install aborts the build instead of
  leaving a config opencode would silently misread.
- After the rewrite, a `jq -e` matrix assertion aborts the build when a resolved
  `model` or `small_model` id names a provider that is not in
  `enabled_providers`, or a model its provider block does not define.
- The opencode-level settings the committed config carries: `shell` zsh, `share`
  disabled, `experimental.subagent_depth` 3, `permission` allow, `update` auto,
  `snapshots` true, the `tool_output` caps (2000 lines, 51200 bytes) and the
  compaction block (`auto` true, `buffer` 100000).
  - The names are opencode 2's. A top-level `subagent_depth`, the compaction
    `tail_turns` and `lsp` are not shipped: opencode 2 ignores the first two
    with a warning and runs no language server for the third.
- One plugin ships, `model-profiles`
  ([.devcontainer/opencode/plugins/model-profiles.js](../.devcontainer/opencode/plugins/model-profiles.js)),
  and the postcreate copies it to `~/.config/opencode/plugins`, where opencode
  finds it without a config entry. It lays the per-model request profile of
  [the registry](../.devcontainer/opencode/lib/model-profiles.js) (temperature,
  thinking and reasoning effort for the GLM models) over each model that has
  one, as a request body overlay.
  - The config lists no npm plugin. The three it used to list were written for
    opencode 1, whose plugins do not run in opencode 2, so none of them could
    load.
- The aliases `ocd` (`opencode`) and `ocdr` (`opencode --continue`) land in the
  container's interactive shell rc.
- No vendor default ships: both providers are optional, the toggles choose which
  are available, and neither key is ever in the config.

## The providers

Two providers ship, each reading its key at request time through the `{env:...}`
interpolation its block carries:

- z.ai max coding plan
  - id: `zai-max`
  - Models: `glm-5.3`, `glm-5.3-flash`, `glm-5.2`, `glm-5-turbo`, `glm-4.7`
  - Key variable: `ZAI_API_KEY`
- openrouter.ai
  - id: `openrouter`
  - Models: `glm-5.3`, `glm-5.3-flash`, `gemini-3.8-flash`, `claude-opus-5`
  - Key variable: `OPENROUTER_API_KEY`

Toggles:

- `ZAI_ENABLED` and `OPENROUTER_ENABLED` come from the profile. `make build
  PROFILE=<name>` lays an override configuration over `devcontainer.json` that
  sets each one to `1` when `opencode.providers` lists the provider and to `0`
  when it does not ([profiles.md](profiles.md#opencode-toggles)).
- `devcontainer.json` carries no default for either. A container that was built
  any other way has no toggle, and provisioning stops naming
  `make build PROFILE=<name>`.
- Only `0` and `1` are accepted; anything else aborts the build naming the
  toggle and the command that sets it.
- Each toggle resolves `enabled_providers` and the default models per this
  matrix:
  - Both on: both providers, `model` `zai-max/glm-5.3`, `small_model`
    `zai-max/glm-5.3-flash`.
  - `OPENROUTER_ENABLED=1` only: openrouter, `model` `openrouter/glm-5.3`,
    `small_model` `openrouter/glm-5.3-flash`.
  - `ZAI_ENABLED=1` only: zai-max with the shipped zai-max defaults.
  - Both off: the `model`, `small_model` and `enabled_providers` keys are
    removed entirely, which means no restriction: both shipped providers still
    load (each `{env:...}` key resolves to an empty string when its variable is
    unset) and opencode picks a default model outside the shipped blocks.

Keys:

- Both keys are secrets of the profile like every credential: add a secret
  named after the variable to the profile, run `make creds-init PROFILE=<name>`
  to store it in the keychain, and `make push-creds PROFILE=<name>` delivers the
  fragment whose startup block exports it, never committed and never in
  `shell.env`. The postcreate warns, never fatally, when a toggle is 1 and its
  key variable (`ZAI_API_KEY` or `OPENROUTER_API_KEY`) is absent from the
  environment, naming the toggle, the secret the profile has to declare, and
  the `make creds-init PROFILE=<name>` and `make push-creds PROFILE=<name>`
  remedy.

Limits and modalities:

- Every model block carries `limit.context` and `limit.output` in tokens, and
  opencode's context-percentage display computes against those numbers, so a
  wrong limit misstates the usage gauge and misfires compaction.
- The exact per-model values live in
  [.devcontainer/opencode.json](../.devcontainer/opencode.json), the single
  source the config, the generator and the tests all read.
- `modalities` names which inputs a model accepts: the two `glm-5.3-flash`
  blocks, `gemini-3.8-flash` and `claude-opus-5` carry image input with text
  output only, which is what the image-delegation rules in the agent harness
  point at.

## The MCP servers

Seven MCP servers ship in the committed config, one entry each; the SSM-backed
three (github, azure-devops and context7) read every organization-specific value
from the environment at spawn time and fail fast naming the variable when one is
missing:

- `playwright`
  - What it does: Browser automation for a session, isolated per launch
  - Credential source, where the value lives: None
  - Toggle or enable step: Ships enabled; disable per user with the jq override
    in
    [project-setup.local.sh.example](../.devcontainer/project-setup.local.sh.example),
    run by hand ([the per-user seam](#the-per-user-seam))
- `context7`
  - What it does: Library and framework documentation search
  - Credential source, where the value lives: The SSM parameter
    `${SSM_CONTEXT7_PREFIX}/api-key`, read by the wrapper at spawn time
    (`SSM_CONTEXT7_PREFIX`, `AWS_REGION`)
  - Toggle or enable step: Ships enabled; set the prefix and `AWS_REGION` in
    `shell.env` and rebuild
- `aws-mcp`
  - What it does: The official AWS MCP: documentation search, API access, region
    checks
  - Credential source, where the value lives: None of its own: it runs on the
    AWS identity the container exports (the SSO session or the static keys
    behind the `aws-export` fragment)
  - Toggle or enable step: Ships enabled, pinned to the `mcp-proxy-for-aws`
    version and region in the command
- `github`
  - What it does: GitHub through a GitHub App installation
  - Credential source, where the value lives: The SSM parameters
    `${SSM_ORG_PREFIX}/github/github-app/app-id` and `.../private-key`; the
    wrapper mints a one-hour installation token (`SSM_ORG_PREFIX`, `AWS_REGION`,
    `GITHUB_APP_TARGET`)
  - Toggle or enable step: Ships enabled; set the three variables in `shell.env`
    and rebuild
- `azure-devops`
  - What it does: Azure DevOps work items, teams and iterations
  - Credential source, where the value lives: The SSM parameter
    `${SSM_ORG_PREFIX}/azure-devops/opencode-pat`, used as BASIC auth for
    `ADO_USER` against `ADO_ORG` (`SSM_ORG_PREFIX`, `AWS_REGION`, `ADO_ORG`,
    `ADO_USER`)
  - Toggle or enable step: Ships enabled; set the four variables in `shell.env`
    and rebuild
- `azure`
  - What it does: Azure resource operations through the az CLI's MCP server
  - Credential source, where the value lives: The az login state at `~/.azure`,
    created in the container
  - Toggle or enable step: Ships enabled; run `az login` in the container
- `gcp`
  - What it does: GCP resource operations through `g-whiz` (installed at
    postCreate)
  - Credential source, where the value lives: The gcloud login state at
    `~/.config/gcloud`, created in the container
  - Toggle or enable step: Ships enabled; run `gcloud auth login` in the
    container, then `gcloud config set project <project>`

- SSO and static keys are both supported for the SSM-backed three: the wrappers
  read whatever value the host CLI resolves at the parameter path at spawn time,
  so the operator can keep a long-lived static value there or refresh it under
  the AWS SSO session, and only an expiring session needs the refresh chain.
- The postcreate probes each SSM parameter's name (never its decrypted value)
  and prints a provisioning-time warning naming the enable step on a miss,
  because opencode starts an MCP server lazily and a wrapper whose credential
  source is absent would otherwise fail mid-session instead.
- The `github`, `azure-devops` and `context7` wrappers read their parameters
  with `aws ssm get-parameter`, so the container needs the [`aws`
  bundle](profiles.md#bundles) for them. A profile that leaves `bundles` out has
  it, and [an EC2 engine requires it](profiles.md#cross-field-rules). In a
  container built without it the postcreate probe warns that the aws CLI or
  `AWS_REGION` is unavailable in the build, and the wrappers have no `aws` to
  call. The `azure` server signs in with `az login`, which needs the `azure`
  bundle, and its postcreate notice is given only when `az` is there.

### The exclusions

Two MCP servers are deliberately absent from the shipped config:

- `stripe`: it requires a Stripe account's secret key, an account-bound
  credential no committed value or parameter path here supplies.
- `image-gen`: it requires an image-capable provider key of its own, and no
  profile secret or parameter path ships for it.
- Adding stripe back is one entry: add one `mcp` entry to the installed config
  through a per-user jq override (`.mcp.stripe = {...}`, supplied as [the
  per-user seam](#the-per-user-seam) describes), and its key as a secret of the
  profile.

## The agent harness

The agent set is generated, never hand-written, from one source of truth:

- [.devcontainer/opencode/lib/generate-agents.mjs](../.devcontainer/opencode/lib/generate-agents.mjs)
  reads the installed config and
  [agents.inputs.json](../.devcontainer/opencode/lib/agents.inputs.json)
  (providers, roles, model tiers, optional concurrency caps) at postcreate, and
  writes the agent files into `~/.config/opencode/agents` plus the deterministic
  manifest `~/.config/opencode/lib/generated-agents.json`.
- The files use opencode 2's agent format: the frontmatter carries
  `description`, `mode`, `model` and `permissions`, an ordered list of
  action, resource and effect rules in which the last matching rule wins.
  opencode 2 names the actions `shell` and `subagent` where opencode 1 had
  `bash` and `task`, and has no `lsp` action.
- It runs for every provider and model the inputs list (both shipped providers
  today); the `enabled_providers` resolution decides which providers opencode
  itself offers, not which agents exist.

The per-provider agent set, one entry per model:

- `<provider>-<model>`, the worker agent (mode subagent): executes delegated
  chunks of work, and may spawn same-provider sub-workers nested up to
  `experimental.subagent_depth` (3) levels.
- `build-<provider>-<model>`, the build driver (mode all): manages development
  and judgment work, and delegates per the tier.
  - A flagship driver does focused dev work directly, delegates parallelizable
    dev chunks to the same-provider flash worker, and delegates review, judgment
    and security checks to the full worker.
  - A flash driver delegates ALL work to its exact flash worker.
  - Delegation is fail-closed through the frontmatter `subagent` rules: a flash
    driver is allowed only its worker, a flagship driver only same-provider
    workers.
- `plan-<provider>-<model>`, the planning agent (mode primary, read-only): file
  edits are denied, and the shell is gated by the generator's read-only
  allowlist (state-changing commands and interpreter calls need explicit
  approval, and secret-value reads are deliberately not allowlisted).
  - A flagship plan agent may spawn both same-provider workers: the full worker
    for judgment and the flash worker for fast research.
  - A flash plan agent is locked to its exact flash worker.
- Image reading flows per the generator's rules: flash agents read images
  directly, and every other agent delegates the image to the same-provider flash
  worker.

Self-tests:

- Four suites ship beside the generator in
  [.devcontainer/opencode/tests](../.devcontainer/opencode/tests):
  `bash-allowlist.test.mjs`, `generated-agents.test.mjs`,
  `model-profiles.test.mjs` and `zai-quota-wait.test.mjs`.
- Run them from the installed config root, where the generator's own ROOT
  resolution points: `node tests/<suite>.test.mjs` (exit 0 is pass). The
  repository's own test run does the same in a copy of that layout, so a change
  to the plugin or the generator fails there and not first inside a container.
- `node lib/generate-agents.mjs --check` reports drift between the generated
  files and a fresh regeneration, and `--dry-run` prints the plan without
  writing anything.

## The keep-alive model

Credentials age at different rates, and the design splits the work between host
and container:

- The host trio keeps credentials alive: the launchd SSO token refresh
  (`aws-sso-refresh`, every 30 minutes), the daily exercise of the other logins
  (`auth-keepalive`) and the catch-up re-auth (`mcp-auth`); these are
  machine-level, outside this repository's targets, and a host without them runs
  the refresh commands by hand when a notice names one.
- The container side reads the pushed AWS fragment's expiry: each `aws-export`
  fragment embeds the session's `Expiration`, and the startup guard compares it
  against the wall clock on every shell start, past expiry exporting nothing and
  printing one `notice:` line that names the credential and the host-side
  refresh command, which takes `PROFILE=<name>`.
- SSO sessions age and need the chain: a fresh `aws sso login` on the host, then
  `make push-creds PROFILE=<name>` (plus `make connect-refresh INSTANCE=<name>`
  for a remote engine whose forward the expired session broke) restores the
  fragment, with no rebuild.
- Static keys do not age: a keychain-stored API key or a static SSM parameter
  value resolves the same way at every spawn, with no refresh chain.

## The per-user seam

Two files, one committed and one not:

- [.devcontainer/project-setup.sh](../.devcontainer/project-setup.sh) is
  committed and runs at postCreate, after provisioning resolved the opencode
  config; it is log-only by default, and its comments are examples, never live
  values.
- [.devcontainer/project-setup.local.sh](../.devcontainer/project-setup.local.sh.example)
  is gitignored, and the postcreate sources it in the same environment context
  after project-setup.sh and after the opencode config is resolved, when it
  exists in the container's workspace.
- No container carries the local file. A container's workspace is a clone, of
  this checkout or of origin at a pinned ref, a clone holds tracked files only,
  and `shell.env` is the one gitignored file a build writes into it
  ([Creating the container](devcontainer.md#creating-the-container)), so a copy
  of the local file in this checkout stays on this Mac and no build sources it.
  The example file is a catalog of per-user commands and not something a build
  reads.

A per-user step reaches a container in one of two ways:

- By hand, for one container: run the command in a shell of that container
  (`make exec PROFILE=<name>`). It edits the container's own files, so it holds
  until `make rebuild PROFILE=<name>` or `make clean PROFILE=<name>` replaces
  the container, and the example file is where to keep the commands to run
  again.
- On every build: add the command to `.devcontainer/project-setup.sh`, committed
  on the branch the build clones. The local engine clones the commits of this
  checkout whether or not they are pushed, and a remote engine clones origin.
  A profile that pins a `tool_ref` clones origin at that ref on every engine
  ([A pinned `tool_ref`](devcontainer.md#a-pinned-tool_ref)), so its container
  has the `project-setup.sh` of the ref and not this checkout's. A committed
  command holds no value and no secret, like everything else in this
  repository.

What the seam is for, with the examples both files carry:

- Pin the session driver: rewrite `model` / `small_model` to another provider's
  pair with one jq line.
- Set the default agent: `default_agent` must name a generated agent, the set
  listed in `~/.config/opencode/lib/generated-agents.json`.
- Toggle one MCP server for this user only: rewrite `.mcp.<name>.enabled` with
  one jq line.
- Restore the state of the gws CLI (Google Workspace), which no MCP server
  reads: copy a backup you keep outside the repository into `~/.config/gws`.
- Provider keys never appear here: they are secrets of the profile, never the
  seam.

## Credential safety

The safety properties, each enforced rather than promised:

- The committed config carries only `{env:...}` interpolations: `zai-max` reads
  `{env:ZAI_API_KEY}` and `openrouter` reads `{env:OPENROUTER_API_KEY}`, and no
  literal key exists anywhere in git.
- The postcreate asserts it: the count of `apiKey` keys must equal the count of
  `{env:...}` interpolations, both shipped provider blocks must carry exactly
  the documented variable, and a violation aborts the build instead of
  installing.
- A key value is never in a file of this repository or of the profile: the
  profile names the secret and the keychain holds the value.
- Fragments ride `docker exec` stdin, never a command line, and
  `make verify-container PROFILE=<name>` re-checks the fragment modes inside the
  container ([What a push writes](profiles.md#what-a-push-writes) lists them).

A new operator's path starts in the profile: a `ZAI_API_KEY` or
`OPENROUTER_API_KEY` secret and the provider in `opencode.providers`
([profiles.md](profiles.md#opencode)). The profile flow in
[environment-setup.md](environment-setup.md) then ends in a container, and four
commands reach opencode:

```sh
make creds-init PROFILE=<name>   # store each keychain secret the profile names
make build PROFILE=<name>        # build, run postCreate, push the profile
make exec PROFILE=<name>         # a shell inside the container
ocd                              # open opencode
```
