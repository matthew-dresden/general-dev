# Skills

The canonical skills home is `.agents/skills/<name>/SKILL.md`. Every skill name
is prefixed `gd-`, and cross-references between skills use the bare `gd-<name>`
form, so the roster is agent-agnostic: any agent that can read this repository
can resolve every name.

- This repository holds one plugin, `devcontainer`, whose manifest is
  `.claude-plugin/plugin.json` at the repository root and whose `skills` field
  names this home. Nothing else in the repository is a plugin, a marketplace or
  a link to the roster.
- Claude Code gets the roster from the released plugin, where each skill is the
  invocation `/devcontainer:gd-<name>`; see [Releasing the
  plugin](#releasing-the-plugin).

## The roster

The list below is the skill roster: one item per skill directory under
`.agents/skills/`.

- `tests/test_skill_lint.py`'s `check_plugin` asserts the item set and the
  directory set are equal, so the list cannot drift from what is actually
  installed, and enforces the rest of the structural contract in the same run:
  - Every `SKILL.md` opens with a `---`-delimited frontmatter block holding a
    `name` that matches its directory and the `^gd-[a-z0-9]+(-[a-z0-9]+)*$`
    pattern, and a non-empty `description` no longer than 500 characters
    (opencode additionally caps descriptions at 1024; both limits are enforced).
    A description too long for one line is folded: `description: >-` with its
    words on the indented lines below, which the check joins with single spaces
    before it counts.
  - Every skill that declares `Interview backend: <backend>` restricts
    `<backend>` to one of `answers.BACKENDS`, and gives a `## Questions` list of
    `field: prompt` items whose field names, as a set, equal
    `answers.required_fields({"backend": <backend>, "host_proxy": True})`.
  - Every skill's `## Checks` list has one item per check, with `Prevents`,
    `Failure message` and `Remedy` items nested under it, and must have a unique
    check name, a unique `Failure message`, and a non-empty `Remedy` in every
    item.
  - Every bare `gd-<name>` reference, in any `SKILL.md`, in this document, or in
    `docs/devcontainer.md`, names a skill present in the roster below.

The family in parentheses after each invocation, such as `(env-)`, is the index
`gd-help` maps in prose.

- gd-env-setup-local: `gd-env-setup-local` (env-): asks the local backend's
  required answers (Section 5.1), writes and verifies the two private files, the
  interview a profile does not replace, checks prerequisites, and ends by naming
  `gd-profile-create` and `make build PROFILE=<name>`
- gd-env-setup-remote: `gd-env-setup-remote` (env-): asks the local backend's
  required answers plus instance name, id, region and profile (Section 5.1),
  verifies the SSO session and instance state, gates any Terragrunt apply behind
  PRECHECK-APPLY, issues certificates, creates the docker context and port
  forward, and ends by naming `gd-profile-create` for a profile whose engine is
  the instance and `make build PROFILE=<name>`
- gd-env-setup-azure: `gd-env-setup-azure` (env-): the azure twin of
  `gd-env-setup-remote`: verifies the `az` login and the two private files,
  asks the location, VM size and the operator's Entra object id, scaffolds with
  `make instance-init INSTANCE=<name> CLOUD=azure LOCATION=<location>`, gates
  the converge behind PRECHECK-APPLY, issues certificates and publishes them
  into the instance's Key Vault, opens the relay forward with
  `make connect-start`, and ends by naming `gd-profile-create` and
  `make build PROFILE=<name>`
- gd-env-setup-gcp: `gd-env-setup-gcp` (env-): the gcp twin of
  `gd-env-setup-remote`: verifies the `gcloud` login and the two private
  files, asks the project, zone and optional VM size, scaffolds with `make
  instance-init INSTANCE=<name> CLOUD=gcp PROJECT=<project-id> ZONE=<zone>`,
  gates the converge behind PRECHECK-APPLY, issues certificates and publishes
  them into the instance's Secret Manager beside their checksum, waits for the
  boot-applied install, opens the IAP tunnel with `make connect-start`, and ends
  by naming `gd-profile-create` and `make build PROFILE=<name>`
- gd-env-doctor: `gd-env-doctor` (env-): asks nothing, delegates the thirteen
  `gd-instance-list` checks by reference rather than restating them, and reports
  every configuration, secrets, container-state and drift finding it does not
  cover for the profile it is given with `PROFILE=<name>`, each with an exact
  remedy; it only reports, it never repairs anything itself
- gd-project-onboard: `gd-project-onboard` (project-): takes a fresh clone to
  ready-for-setup with `make init` and `make keybindings`, and ends by naming
  the env- setup skill for the chosen backend and then `gd-profile-create`
- gd-instance-create: `gd-instance-create` (instance-): provisions one instance
  through `make instance-init`, `make instance-plan` and `make instance-deploy`
  behind PRECHECK-APPLY, linking the id with `make instance-link`
- gd-instance-fleet: `gd-instance-fleet` (instance-): runs status, stop, start
  and (behind its own confirmation) destroy across every configured instance
  through the `ALL=1` targets, reporting a per-instance result table
- gd-instance-list: `gd-instance-list` (instance-): defines the validation
  contract the other skills reuse: the thirteen checks of Section 4.2.1 (six
  local, seven remote), asking which instance only when Section 4.1.1 resolution
  is ambiguous, fixing only what is reversible and needs no operator credential
  (selecting an existing context, re-establishing a port forward), and ending in
  a per-check verdict table
- gd-instance-destroy: `gd-instance-destroy` (instance-): destroys one instance
  behind GATE-DESTROY, recording the two-part precheck (operator confirmation,
  and the volume verified free of unpushed work before the confirmation is
  requested), then verifying every derived artifact is gone
- gd-engine-ssh: `gd-engine-ssh` (instance-): owns the ssh engine kind's
  lifecycle: scaffolds the engine.json manifest with `make engine-init`, proves
  reachability with the one-shot `make engine-verify`, drives the forward with
  `make connect-start`/`make remote`, builds a profile's container on it with
  `make build PROFILE=<name>`, and tears the engine whole down with
  `make engine-remove` behind its `CONFIRM=remove` gate, refusing while a project
  container still exists on the engine
- gd-container-local: `gd-container-local` (container-): asks nothing, delegates
  engine reachability (and with it the `rdc_backend` local-against-remote
  selection) to `gd-instance-list`, then resolves the container of one profile
  through `rdc_container_ids` and `rdc_require_container` and picks
  `make build PROFILE=<name>`, `make start PROFILE=<name>`,
  `make restart PROFILE=<name>` or `make reopen PROFILE=<name>`, verifying by
  re-reading state after every action; it never destroys anything and ends with
  a running container
- gd-container-remote: `gd-container-remote` (container-): the remote twin of
  `gd-container-local`: opens the SSM port forward as a background daemon with
  `make connect-start` and manages its lifecycle (status, stop, refresh, list),
  selects the engine with `make remote`, then builds or resumes a profile's
  container through the same state diagnosis against the checkout cloned into
  the profile's volume on the instance
- gd-container-verify: `gd-container-verify` (container-): read-only state
  verification through `make status` and `make check PROFILE=<name>`, plus
  `make list-containers` when the question spans engines rather than the active
  one, flagging uncommitted changes, branches with no upstream and unpushed
  commits in every repository of the workspace, on any engine, and naming the
  remedy without repairing
- gd-container-lifecycle: `gd-container-lifecycle` (container-): asks for
  confirmation, always, taken against an inventory of what
  `make clean PROFILE=<name>` or `make rebuild PROFILE=<name>` will destroy (the
  container, its private volumes, its image; the Claude state volume only for a
  clean) and what will survive (shared volumes, the base image, and for a rebuild
  the Claude state volume); explains the unpushed-work and uncommitted-config
  guards rather than only enforcing them, never sets `FORCE` itself, destroys
  container state only (never an instance, which stays behind `GATE-DESTROY`),
  and ends by reporting what was destroyed and what survived from a fresh
  post-operation read
- gd-creds-setup: `gd-creds-setup` (creds-): asks which credential, manages the
  secrets of the profile and the keychain items they name entirely through
  `make creds-init PROFILE=<name>` and `make push-creds PROFILE=<name>` (never a
  value on a command line, never a value rendered into the conversation),
  verifies every store by re-reading the keychain rather than trusting the
  command's own exit code, and ends by naming every credential affected and what
  now holds it
- gd-creds-rotate: `gd-creds-rotate` (creds-): replaces one stored credential:
  deletes the old keychain item, stores the replacement through
  `make creds-init PROFILE=<name>`, re-pushes, and verifies by re-reading the
  keychain and the container
- gd-creds-doctor: `gd-creds-doctor` (creds-): verifies the credential path end
  to end by running `gd-env-doctor`'s secrets checks on demand and driving each
  finding's repair through the creds- make targets
- gd-profile-create: `gd-profile-create` (profile-): creates a profile as a copy
  of an existing one with `make profile-init PROFILE=<new> FROM=<existing>`,
  interviews for what differs, edits the copy by names only, checks it with
  `make profile-validate PROFILE=<name>` and `make profile-check`, and ends at
  the pull request in the profiles repository titled `feat(<name>): add the
  profile`, never accepting a secret value
- gd-profile-apply: `gd-profile-apply` (profile-): applies a profile to its
  container by checking this machine with `make profile-validate PROFILE=<name>`,
  previewing with `make profile-diff PROFILE=<name>`, pushing with
  `make push-creds PROFILE=<name>` and verifying with
  `make verify-container PROFILE=<name>`; rebuilds, through
  `gd-container-lifecycle`, only when a runtime change needs it
- gd-profile-doctor: `gd-profile-doctor` (profile-): read-only diagnosis of one
  profile, running `make profile-validate PROFILE=<name>`,
  `make verify-container PROFILE=<name>`, `make profile-diff PROFILE=<name>` and
  `make status` and naming the fix for each finding; repairs nothing
- gd-cert-lifecycle: `gd-cert-lifecycle` (cert-): asks which instance, creates
  the CA and issues the server and client certificates on first use, rotates the
  client certificate with the instance left running, reports expiry (the
  `make cert-status` view), states that certificate revocation does not exist
  and that removing the principal's `ssm:StartSession` grant is the mechanism,
  and ends every material-changing operation by rewriting the docker context and
  completing a handshake before reporting success
- gd-skills-install: `gd-skills-install` (skills-): wires opencode's skill
  surface to the canonical `.agents/skills` home by symlink, never a copy, and
  tells Claude Code's route (the released plugin) rather than wiring it;
  verifies every `gd-*` name resolves through the agent; drives
  `make skills-install` with AGENT= and SCOPE= (global symlink, project native,
  or the printed runtime incantation)
- gd-skills-remove: `gd-skills-remove` (skills-): removes a skill from one
  agent's surface by unwiring, deleting only a symlink resolving inside this
  repository, with the canonical copy verified to survive; drives
  `make skills-remove`
- gd-skills-scope: `gd-skills-scope` (skills-): records which scope an agent
  surface receives (global symlink, the checkout read natively, or the printed
  one-shot runtime incantation), in that surface's own configuration, never by
  deleting from the canonical home; drives `make skills-install` and verifies
  with `make skills-list`
- gd-quality: `gd-quality` (cross-cutting): asks nothing, reads the sub-target
  set `make validate` invokes from the Makefile itself rather than a copy
  embedded in the skill, interprets each failing sub-target's root cause and
  fixes it, never suppresses a finding (no bypass annotation, no linter-ignore
  entry, no raised threshold, no narrowed `SPELL_FILES`),
  stops and asks for human approval on a suspected false positive, hands
  anything else it cannot fix to `gd-env-doctor` or the operator, and ends by
  reporting the exit code of a fresh `make validate` run
- gd-help: `gd-help` (cross-cutting): the roster index: maps the eight families,
  names the one skill to invoke for a stated goal, and points at the make
  targets each family drives

## Installing for agents

The roster above serves any agent you run on this Mac; wiring opencode is the
`make skills-install` family, driven interactively by `gd-skills-install`
(undone by `gd-skills-remove`, recorded in an agent's own configuration by
`gd-skills-scope`). Claude Code is not wired by this repository: it installs the
released plugin.

- Two selectors form the matrix, both defaulted by the Makefile (`AGENT=both`,
  `SCOPE=global`) and validated with their accepted sets named on any other
  value:

- opencode
  - SCOPE=global: symlink `general-dev-skills` in `~/.config/opencode/skills`
  - SCOPE=project: native: opencode reads `.agents/skills` directly, nothing to
    wire
  - SCOPE=runtime: prints the `OPENCODE_CONFIG` one-shot
- claude
  - SCOPE=global: not wired: says it installs the released plugin
  - SCOPE=project: not wired: says the same
  - SCOPE=runtime: prints the `claude --plugin-dir` one-shot
- both
  - SCOPE=global: both entries above
  - SCOPE=project: both entries above
  - SCOPE=runtime: both entries above

Every combination is a native-Mac operation touching no devcontainer: a
devcontainer is not an install target, because the roster lives in the checkout
that builds the container, not in any image.

The global scope's one symlink points at this checkout's `.agents/skills` with
an absolute target, which is fine for a Mac-personal install and is recorded by
the install output and `make skills-list`.

- Removal is safe next to your own skills by construction: `make skills-remove`
  deletes only a symlink whose resolved target is this repository's skills home.
- A personal skill of yours (a real directory, or a link resolving anywhere
  else) is named in a refusal and left untouched, and install likewise refuses
  to replace an existing `general-dev-skills` entry it did not create.
- Nothing outside the one named path is ever addressed.

The project scope needs no wiring on the opencode side, because `.agents/skills`
is the checkout opencode runs in, so it is read natively.

- Claude Code has no filesystem route to wire. A symlink in `~/.claude/skills`
  loads nothing, because Claude Code reads one folder level there and the roster
  is a folder of folders, and a plugin that is a folder is not an install.
- An earlier release did create that symlink for `AGENT=claude SCOPE=global`.
  `make skills-remove` and `make skills-list` still find and remove it, by the
  same rule as any other link: only if it resolves to this repository's skills
  home.

The runtime scope changes no filesystem state: it prints a one-shot incantation
for launching the agent against this checkout from outside it, and never
executes it; the operator decides:

```sh
make skills-install AGENT=opencode SCOPE=runtime
```

The opencode incantation carries one caveat worth knowing: an `OPENCODE_CONFIG`
override replaces the project config rather than merging with it, so the printed
JSON embeds the provider/model block read from `.devcontainer/opencode.json` at
generation time plus the `skills.paths` override. A bare skills-only file would
launch opencode with no provider at all.

- The Claude Code incantation is `claude --plugin-dir <checkout>`, which loads
  this checkout as the plugin for one session through its root manifest. It is a
  way to try a change before it is released, not an install.
- It is printed only when the installed build advertises `--plugin-dir` (decided
  from `claude --help` at run time). A build without it gets an explicit
  unsupported message pointing at [Releasing the plugin](#releasing-the-plugin).

For where this wiring sits in the fresh-machine sequence, see
[environment-setup.md](environment-setup.md).

## Releasing the plugin

Claude Code installs a plugin from its git repository with the repository root
as the plugin root.

- The root manifest, `.claude-plugin/plugin.json`, names the canonical roster in
  its `skills` field, `./.agents/skills`, a path that stays inside the root.
- A release is the git tag `devcontainer--v<version>`, and the tag is the
  plugin's only version. The manifest carries no `version`: Claude Code installs
  the commit the tag names, and a `version` field would only change the label it
  displays, which would go stale at the next release.
- `tests/test_release_manifest.py` pins the `skills` path, pins `name` to the
  invocation prefix documented here, fails when the manifest carries a
  `version`, and fails when `.claude/settings.json` registers this checkout as a
  `directory` marketplace, so a session here loads the plugin from its release
  tag and never as a second copy from this folder.

Every merge to `main` is a release, and the pull request title decides its
version. Nothing is run by hand.

- A pull request merges by squash, with its title as the commit subject; the
  merge settings are listed in [gd-kit.md](gd-kit.md#github-settings).
- The title must be an approved Conventional Commit title,
  `type(scope)!: description`, at most 100 characters, with the type one of
  `feat`, `fix`, `perf`, `refactor`, `docs`, `test`, `build`, `ci`, `chore`,
  `style` or `revert`. The scope and the `!` are optional.
  `.github/workflows/pr-title.yml` runs `make pr-title` as the `pr-title` check
  on every pull request, again whenever its title is edited, and the `main`
  ruleset requires that check to pass before a merge. `make pr-title` reads the
  title from the environment variable `PR_TITLE`, so the same command checks a
  title on a developer's machine.
- On every push to `main`, `.github/workflows/release.yml` runs `make release`,
  which runs `devcontainer_config.plugin_release`. It reads the subjects merged
  since the newest release tag and releases at the highest level among them: `!`
  makes a major release, `feat` a minor one, and any other type a patch. Before
  any release exists, the first is `0.1.0`.
- It creates the annotated tag on the merge commit, pushes it, and creates the
  GitHub Release with generated notes. When the newest tag has no GitHub
  Release, because a run pushed the tag and then failed, the next run creates
  it.
- `gd_kit.conventional` holds the title rules, and both the check and the
  release read them, so a title the check approves is a title the release acts
  on. `gd_kit.semver` reads the tags and the version arithmetic and
  `gd_kit.release` does the tagging, which `devcontainer_config.plugin_release`
  drives with this plugin's name from the manifest; the package is described in
  [gd-kit.md](gd-kit.md).
- The merge settings and the `main` ruleset are declared in
  `config/github-settings.json` and listed in
  [gd-kit.md](gd-kit.md#github-settings). `make github-verify` compares them
  with the live repository and `make github-apply` writes them. A pull request
  merges by itself once every required check passes; [ADR
  0002](adr/0002-autonomous-merge.md) records that decision.

A consumer lists this repository in a marketplace as an unpinned `url` source
and declares a semver range on the plugin. Claude Code then resolves the highest
tag inside the range when it installs or updates, so a new minor or patch
release arrives and a new major does not. The [claude-config
documentation](https://github.com/matthew-dresden/claude-config/blob/main/docs/administration.md#external-skills)
describes this Mac's configuration.

## Flows

Some recurring developer actions are not a single make target but a named flow:
a judgment, an answer, or a multi-step procedure spanning several targets.

- Each flow below is listed once here and referenced by name in every covering
  skill's body as the backticked `` `flow: <name>` `` marker, so the
  correspondence is exact in both directions.
- `tests/test_skills_coverage.py` fails when a flow listed here is missing from
  a covering skill's body, and when any skill references a flow this section
  does not list.

| Flow | Covering skill(s) |
|---|---|
| `keybindings setup` | gd-project-onboard |
| `ENGINE multi-engine addressing` | gd-container-local gd-container-remote |
| `INSTANCE_ID link recovery` | gd-instance-create |
| `credential expiry troubleshooting` | gd-creds-doctor |
| `scanner-blocked-commit remedy` | gd-quality |
| `opencode/claude agent setup pointers` | gd-skills-install |

## Coverage guarantee

Coverage over the make-target surface is test-enforced.

- `tests/test_skills_coverage.py` parses the live `make help` output and the
  declared names in `tests/data/help-unadvertised.txt`, the same two sources
  `tests/test_help_snapshot.py` uses to account for every `.PHONY` target.
- It fails, naming each uncovered target, if any target in that union is
  referenced by no `SKILL.md` under `.agents/skills`.
- The same suite pins the roster's structure: every `SKILL.md` carries exactly
  one `## Invocation map` heading, the one section where the make targets a
  skill drives are declared.
- A make target added without a covering skill, a skill body losing its
  invocation map, and a flow drifting on either side of the table above each
  fail `make test`.

A skill names the profile it acts on, and the roster is held to the same rule.

- `tests/test_skills_profile_targets.py` fails when a `SKILL.md`, or this
  document, runs a make target that acts on a container without
  `PROFILE=<name>`, or `ALL=1` on the fleet forms that refuse a profile, and
  when either holds an interface the profile build removed, such as a
  container selector or a credentials manifest the profile replaced. It lists
  each offending line by file and number.
- `tests/acting_targets.py` is the one list of the acting targets and the one
  reading of a command, so the test over the other documents asks the same
  question. A test over `make help` keeps the list true: each target in it must
  advertise `PROFILE=<name>`.
