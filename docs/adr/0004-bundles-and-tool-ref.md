# 0004: A container is built from the bundles and the tool ref its profile names

## Status

Accepted.

## Context

In release 1.0.0 every container held the same tools, because one file,
`.devcontainer/devcontainer.json`, listed every feature of the image. A
container was also built from the checkout it was started from, so a profile
could not ask for fewer tools and could not be built from a release of this
repository. Both are choices a profile makes, and both must be reviewable by
name and carry no value.
[The profile reference](../profiles.md) holds the two keys, `bundles` and
`tool_ref`, and this record keeps the decisions behind them.

## Decision

- The override replaces the file. The Dev Containers CLI reads the override
  config in place of `devcontainer.json` and does not merge the two, and the one
  option that merges, `--additional-features`, can only add. So on every build
  the features of a container are rebuilt as the core plus the bundles of the
  profile, and the override sets `features` to that. A bundle that is left out
  is not installed.
- The core and the bundle files. `.devcontainer/devcontainer.json` holds the
  core, the features every container has. Each bundle is a file of its own,
  `.devcontainer/bundles/<name>.json`, that holds the feature ids and options of
  that bundle and nothing else, so an id is written in one place. The names,
  their canonical order and the commands each puts on the path are written once,
  in `gd_kit.profile.bundles` ([gd-kit](../gd-kit.md)), and what each bundle
  holds is in [the profile reference](../profiles.md#bundles).
- The default and the legacy layout. A profile that leaves `bundles` out gets
  `aws`, `azure`, `k8s` and `terraform`, the four bundles release
  `devcontainer--v1.0.0` installed in every container, with the same options, so
  a profile written before bundles builds the image it always did. `node-extra`
  is opt-in: it is installed only when a profile lists it. A release before
  bundles has no `bundles` folder, and its `devcontainer.json` holds every
  feature. The layout is told apart by that folder, not by the name of a
  release, since the name of a tag is no proof of what it holds. Such a layout
  accepts a profile that leaves `bundles` out or lists exactly those four, and
  refuses every other selection with a message that names the four. Reading
  another selection as the four would be a fallback, so it is refused.
- `schema` stays `1`. Both keys are optional and additive, so a profile that
  holds neither is the profile it was. A release from before the keys refuses a
  profile that holds either, as a key it does not know, so a profiles repository
  moves its pin of gd-kit to a release that reads them before it adds one.
- The container records what it was built with. A build sets
  `DEVCONTAINER_BUNDLES` (the bundles, comma separated, empty for the core only)
  and `DEVCONTAINER_TOOL_REF` (the ref as written, empty for none) in the
  environment of the container, on every build. `profile-diff` and
  `verify-container` read them back the way they read the opencode toggles,
  since a push cannot change an environment variable, and report a difference as
  needing a rebuild ([Entries that need a
  rebuild](../profiles.md#entries-that-need-a-rebuild)).
- `TOOL_REF` is the selection key, and `PROFILE_REF` is not. `PROFILE_REF`
  already names the commit of the profile's own folder in the profiles
  repository, and a container records it as a label. A tool ref names a release
  of this repository, which is another thing, so it has a key of its own and
  each name keeps one meaning.
- The one rule of `tool_ref`: the orchestrator is always the checkout. The
  Makefile, `container.sh` and gd-kit that run are the ones of the checkout the
  person is in. The ref controls only what goes into the container, which is its
  `.devcontainer` folder, exported at the ref, and the clone in its workspace
  volume ([`tool_ref`](../profiles.md#tool_ref)).
- `DEV=1` is the only switch that widens the refs a profile may pin. A release
  tag is the pinned form. A branch moves and a commit names no release, so both
  are refused unless `DEV=1` is given, for work on the tooling itself. The tag
  rules and the floor below still apply.
- A pinned build clones origin at the ref on every engine, the local one
  included. The ref must exist on origin, so there is nothing to clone from the
  checkout, and the build needs this machine's credential for origin, which the
  clone of a remote engine already needed. The two checks that are about this
  checkout's `.devcontainer` are skipped, since the container no longer holds
  it. [A pinned `tool_ref`](../devcontainer.md#a-pinned-tool_ref) lists what
  changes.
- The floor is `devcontainer--v1.0.0`, the first release that reads profiles,
  held for each schema version in `SCHEMA_FIRST_RELEASE`. A ref that does not
  contain it is refused. The resolver checks it, since that needs origin, and
  the schema checks only the shape of the text, so a profile is valid offline.
- An EC2 engine needs the `aws` bundle. The postCreate of the container reads
  the store of its configuration with the AWS CLI, and the opencode wrappers
  read their credentials with it. A profile on that engine that leaves the
  bundle out is refused with a message that names the fix, and `aws` is never
  added for it, since adding it would change what the profile says.
- A container built before bundles were recorded, which is one of any release
  before 1.1.0 (1.0.0 and 1.0.1), records no bundles. `profile-diff` says
  `(not recorded)` and that a rebuild records them, and `verify-container` fails
  it with the same remedy until it is rebuilt once. The bundles are not read as
  the four from the absence of a record, since an absence says nothing of what
  the container holds.

## Consequences

- A profile can choose its tools and be built from a release, and a profile that
  holds neither key builds what it did.
- An existing container needs one rebuild to get its record. A rebuild removes
  the container and its workspace volume behind the unpushed-work guard, as
  every rebuild does, and [the upgrade
  note](../environment-setup.md#a-container-built-before-bundles-were-recorded)
  says to run `make check PROFILE=<name>` first.
- The container records the ref text, not the commit, so a moved tag is
  invisible to `profile-diff` until a rebuild resolves it again. That is
  deliberate: a record of the commit would be a value nobody asked for.
- A tag that no branch of origin contains reads as unpushed work in the clone,
  so a rebuild of it needs `FORCE=1`.
  [The profile reference](../profiles.md#tool_ref) says what was proved.
- A bundle is a file in `.devcontainer/bundles` and a name in
  `gd_kit.profile.bundles`, and tests keep the two equal, so a name cannot be in
  one and not the other.
- A pinned build on the local engine needs an `origin` remote, this machine's
  credential for it, and the coreutils `timeout`, which is `gtimeout` on macOS.
- The tools the Dockerfile installs, `gcloud` and the AWS session manager
  plugin, are in every container whatever its bundles are.
