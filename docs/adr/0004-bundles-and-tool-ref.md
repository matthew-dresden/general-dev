# 0004: A container is built from the bundles and the tool ref its profile names

## Status

Accepted.

## Context

Every container used to hold the same tools, because one file,
`.devcontainer/devcontainer.json`, was the whole definition of the image's
tools. A container was also built from the checkout it was started from, so a
profile could not ask for fewer tools and could not be built from a release of
this repository. Both are choices a profile makes, and both must be reviewable
by name and carry no value.
[The profile reference](../profiles.md) holds the two keys, `bundles` and
`tool_ref`, and this record keeps the decisions behind them.

## Decision

- The override replaces the file. The Dev Containers CLI reads the override
  config in place of `devcontainer.json` and does not merge the two, and the one
  option that merges, `--additional-features`, can only add. So on every build
  the features of a container are rebuilt as the core plus the bundles of the
  profile, and the override sets `features` to that. A bundle that is left out
  is not installed.
- A bundle owns what exists because of its tools. It is the tools, and the VS
  Code extensions and settings that are there only because of them, so a profile
  that leaves a bundle out has none of the three. What is there for every
  container is the core's. [A table on the container
  page](../devcontainer.md#what-owns-each-tool-extension-and-setting) says who
  owns each tool, extension and group of settings and why, and tests read it
  against the files, so a part of a container cannot be added or kept after its
  reason is gone without its owner being said.
- The core and the bundle files. `.devcontainer/devcontainer.json` holds the
  core, the features every container has. Each bundle is a file of its own,
  `.devcontainer/bundles/<name>.json`, that holds up to three keys and no other:
  `features` (the feature ids and options, so an id is written in one place),
  `pipx` (its pipx tools, by name) and `customizations.vscode` (its `extensions`
  and `settings`). A file with any other key is refused naming the file. The
  names, their canonical order and the commands each puts on the path are
  written once, in `gd_kit.profile.bundles` ([gd-kit](../gd-kit.md)), and what
  each bundle holds is in [the profile reference](../profiles.md#bundles).
- Pipx tools are named by the bundle and installed by the core's Python feature.
  Installing a pipx tool through a feature of its own failed every image build,
  and the Python feature already installs a list of tools into the same place.
  So a bundle names its tools, never a version, and the override sets the
  feature's `toolsToInstall` to the sorted union of those of the profile's
  bundles and its `installTools` to `"true"`, or to `"false"` when no bundle
  adds one. The core names no tool of its own.
- Extensions and settings are merged by rule. The extensions are the core's list
  and then each bundle's, each once. An entry that starts with `-` excludes an
  extension and is dropped when the core or a selected bundle lists it, so the
  core can exclude what only a bundle uses, as the ESLint extension that the
  `node` feature adds, and that bundle claims it. A setting that two sources give
  different values is refused naming both and the key, a value that is an object
  is compared whole and not key by key, and equal values are one.
- The `node` bundle holds TypeScript and ESLint, and sits beside `python`. Both
  are also names of core features, and a name that is a bundle is read as the
  bundle, so listing either asks for the bundle and only a core feature that is
  no bundle is refused as a core name.
- The base and Node are the latest LTS and every other version is the latest,
  except Python. The image is built from
  `mcr.microsoft.com/devcontainers/base:ubuntu`, the tag that moves to each new
  LTS, and every feature is at its `latest` tag, with options that say
  `latest`, `lts` for Node or `none`. The requirement is the latest Ubuntu LTS
  and Node LTS and the latest stable of everything else, not a pin, so what a
  build installs is the latest at build time, and the one option that names a
  release is the `version` of the Python feature, which names the newest line
  the feature can verify. The golden copy of the core's features, which a test
  holds equal to the core, repeats that option, and no other file of this
  repository names a version for the image
  ([Versions](../devcontainer.md#versions)). [The reason Python is the
  exception](../devcontainer.md#the-python-line-is-the-newest-one-its-feature-verifies)
  is stated there once.
- The npm that ships with Node is an exception of its own, besides Python, whose
  `version` is the one option that names a release. `npmVersion` is `none`, so
  the container uses the npm that ships with Node LTS and not the latest npm.
  [The container page](../devcontainer.md#npm-is-the-one-that-ships-with-node)
  holds the reason and the evidence, and the value is to be revisited.
- A setting stays only if something reads it. A key of
  `customizations.vscode.settings` has to be registered with a scope the machine
  settings honor, since that is the file the settings reach, and has to hold a
  value of the registered type, which the audit read for each key and a test
  holds for the four whose value it changed. A key the sources cannot settle is
  classed `UNSURE`, kept, and reported with what is open. [The
  audit](../devcontainer.md#audit-of-the-settings) gives every key a class and
  the evidence for it, and a test fails a key the audit calls dead or
  ineffective that a file still holds, a kept key that no file holds, and a key
  that the audit does not list.
- A tool no feature installs is installed by a step the build gates. The AWS
  session manager plugin and the Google Cloud CLI have no registry feature, so
  steps of the Dockerfile install them. The override passes the bundles of the
  profile to the image build as the argument `GD_BUNDLES`, and each step begins
  with a gate that skips it unless the argument names its bundle. The argument
  defaults to empty, so a build given no bundles installs neither tool. A
  Dockerfile that gates its steps in any other way, or has no step for a bundle
  that claims one, is refused before the build starts, since a step that always
  runs or never does would say nothing
  ([the layers](../devcontainer.md#definition)).
- The default. A profile that leaves `bundles` out gets the default bundles,
  which [the profile reference](../profiles.md#bundles) lists. The other bundles
  are opt-in, so no profile gets a tool that it did not ask for. A config with
  no `bundles` folder is refused whatever the profile selects, and never built
  with a guessed set of bundles, since that would be a fallback
  ([the rule](../profiles.md#cross-field-rules) is in the profile reference).
- The order of `features`. The override writes the core first and then the
  bundles in canonical order. The Dev Containers CLI reads `features` as a
  mapping and orders installation by dependency, and within a round by the
  resource name of each feature, so the order of the keys changes nothing in the
  image. A test pins the order the override writes.
- `schema` stays `1`. Both keys are optional and additive, so a profile that
  holds neither still loads. A release from before the keys refuses a
  profile that holds either, as a key it does not know, so a profiles repository
  moves its pin of gd-kit to a release that reads them before it adds one.
- The container records what it was built with. A build sets
  `DEVCONTAINER_BUNDLES` (the bundles, comma separated, empty for the core only)
  and `DEVCONTAINER_TOOL_REF` (the ref as written, empty for none) in the
  environment of the container, on every build. `profile-diff` and
  `verify-container` read them back from the environment of the container,
  since a push cannot change an environment variable, and report a difference as
  needing a rebuild ([Entries that need a
  rebuild](../profiles.md#entries-that-need-a-rebuild)).
- `TOOL_REF` is the selection key, and `PROFILE_REF` is not. `PROFILE_REF`
  already names the commit of the profile's own folder in the profiles
  repository, and a container records it as a label. A tool ref names a release
  of this repository, which is another thing, so it has a key of its own and
  each name keeps one meaning.
- The orchestrator is always the checkout, and the ref is trusted like it. The
  Makefile, `container.sh` and gd-kit that run are the ones of the checkout the
  person is in. The ref controls what the container is built from: its
  `.devcontainer` folder, exported at the ref and read whole, and the clone in
  its workspace volume ([`tool_ref`](../profiles.md#tool_ref)). That is more than
  what goes into the container, because the override carries every key of the
  `devcontainer.json` of the ref, the host-side keys included. `initializeCommand`
  runs on this machine as this user, and `runArgs` and `mounts` reach the
  engine, so a pinned ref is trusted exactly as this checkout's own
  `.devcontainer/` is. Refusing those keys in a pinned export was considered and
  not done: the checkout's own file holds the same keys, and a refusal would
  break their legitimate use. The review of a profiles repository sees the name
  of a ref and not what it does, which is the reason the trust is written here.
- `DEV=1` is the only switch that widens the refs a profile may pin. A release
  tag, `devcontainer--v<major>.<minor>.<patch>`, is the pinned form, and a tag of
  any other name is refused without it. A branch moves and a commit names no
  release, so both are refused too unless `DEV=1` is given, for work on the
  tooling itself. The floor below still applies.
- A pinned build clones origin at the ref on every engine, the local one
  included. The ref must exist on origin, so there is nothing to clone from the
  checkout, and the build needs this machine's credential for origin, which the
  clone of a remote engine already needed. The seed stores that credential as an
  https one, so an origin that is not an https URL is refused before anything is
  made, an ssh address and an http URL included, and so is an origin whose URL
  holds a password ([A pinned `tool_ref`](../devcontainer.md#a-pinned-tool_ref)
  has the rule). The two checks that are about this checkout's `.devcontainer`
  are skipped, since the container no longer holds it. [A pinned
  `tool_ref`](../devcontainer.md#a-pinned-tool_ref) lists what changes.
- The ref is resolved once per run, before any volume exists, so a refusal makes
  nothing and a rebuild destroys nothing. The resolver exports the folder into a
  cache keyed by the commit, since the image build runs what the cache holds as
  root. An entry is verified against the tree of its commit on every use,
  written to `.partial-<commit>` and renamed when whole, written by one resolve
  at a time under `.lock`, and kept in a folder of mode `0700` that is refused
  when another user owns it or others can write it. An export refuses a
  symlink, a submodule and a path outside `.devcontainer/`, and a name that is
  both a tag and a branch on origin is refused, since a profile cannot say which
  it means. [The tool cache](../environment-files.md#the-tool-cache) holds the
  layout.
- The floor is `devcontainer--v2.0.0`, the oldest release this tool builds from,
  held for each schema version in `TOOL_REF_FLOOR`. A ref that does not contain
  it is refused. The resolver checks it, since that needs origin, and the schema
  checks only the shape of the text, so a profile is valid offline.
- An EC2 engine needs the `aws` bundle. The postCreate of the container reads
  the store of its configuration with the AWS CLI. A profile on that engine that
  leaves the bundle out is refused with a message that names the fix, and `aws`
  is never added for it, since adding it would change what the profile says.
- A container built before bundles were recorded, which is one of any release
  before 2.0.0 (1.0.0 and 1.0.1), records no bundles. `profile-diff` says
  `(not recorded)` and that a rebuild records them, and `verify-container` fails
  it with the same remedy until it is rebuilt once. The bundles are not read as
  the default from the absence of a record, since an absence says nothing of
  what the container holds.

## Consequences

- A profile can choose its tools and be built from a release, and a profile that
  holds neither key still loads and gets the default bundles.
- An existing container needs one rebuild to get its record. A rebuild removes
  the container and its workspace volume behind the unpushed-work guard, as
  every rebuild does, and [the upgrade
  note](../environment-setup.md#a-container-built-before-bundles-were-recorded)
  says to run `make check PROFILE=<name>` first.
- The container records what the profile says and no value that nobody asked
  for. An absent `bundles` key therefore records the default bundles
  explicitly, and the ref is recorded as the text the profile holds, not the
  commit it resolved to, so a moved tag is invisible to `profile-diff` until a
  rebuild resolves it again. This is a decision and not an oversight.
- A tag that no branch of origin contains reads as unpushed work in the clone,
  so a rebuild of it needs `ALLOW_UNPUSHED=1`.
  [The profile reference](../profiles.md#tool_ref) says what was proved.
- A bundle is a file in `.devcontainer/bundles` and a name in
  `gd_kit.profile.bundles`, and tests keep the two equal, so a name cannot be in
  one and not the other.
- A pinned build on the local engine clones origin as a build on a remote engine
  does, so it needs what that build needs: this machine's git credential for
  origin, asked for under a time limit, and the coreutils `timeout` that gives
  the limit, which is `gtimeout` on macOS. The call that resolves the ref is
  bounded by it too.
- No feature tag is pinned, `node` included: each of its two features and each
  npm package is at `latest`, like every other feature of the core and of the
  bundles ([Versions](../devcontainer.md#versions)). A rebuild can therefore
  pick up a release that breaks something. The one pin is an option and not a
  tag, the `version` of the Python feature, so a rebuild can pick up a new
  release of the line that option names and not the next line.
  A `tool_ref` pins the definition of the container and not the image, since a
  feature at `latest` resolves when the image is built.
- A config with no `bundles` folder is refused whatever the profile lists,
  naming the config folder and the oldest release a `tool_ref` may name, since
  every build reads the bundle files of its config. A config that has a
  `bundles` folder and a Dockerfile whose steps are not gated is refused for a
  profile that lists `aws` or `gcp`, naming the Dockerfile and the bundle. No
  release is such a config, so that refusal is for a ref pinned with `DEV=1`.
- `ci-pinned` ties a required check to the frozen content of a release, whose
  Dockerfile downloads the session manager plugin from a path that moves and
  whose features are at `latest`. A release cannot be patched, so when that
  content stops building, the profile is re-pointed at a later release, or at
  the floor of a later schema, which `TOOL_REF_FLOOR` holds for each schema
  version. It was the floor, 2.0.0, whose Python feature is at `latest`, which a
  build refuses once the feature does not verify the interpreter
  ([the refusal](../devcontainer.md#a-build-refuses-an-interpreter-the-feature-did-not-verify)),
  so it pins `devcontainer--v3.4.3`, the first release whose Python feature
  names a line the feature verifies. `TOOL_REF_FLOOR` still holds 2.0.0, since a
  profile may pin any release from there and must keep validating, and a build
  of one that pins a release before the pin is refused until its `tool_ref` is
  re-pointed. A repository or fork whose origin has no `devcontainer--v2.0.0`
  tag sees the resolver's refusal, `origin has no tag devcontainer--v2.0.0`, and
  not a build.
