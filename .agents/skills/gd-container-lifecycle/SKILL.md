---
name: gd-container-lifecycle
description: >-
  Destroys the container state of one profile (a clean or a rebuild) only after
  an inventory-grounded confirmation with no default answer, explaining the
  unpushed-work and uncommitted-config guards rather than only enforcing them,
  and reports what was destroyed and what survived from a fresh post-operation
  read; never destroys an instance.
---

# gd-container-lifecycle

Section 4.2's own roster entry gives `gd-container-lifecycle` a label no other
skill in it carries: it "Asks" not "Nothing" but "Confirmation, always." It
"Does" a clean or a rebuild, "explaining the work-loss guards rather than only
enforcing them," and it "Ends by" stating "What was destroyed and what
survived." Both operations this skill runs destroy container state, and the case
where a confirmation feels unnecessary is exactly the case where the operator's
own model of what exists is most likely wrong, so this skill takes an inventory
first (`## Inventory`) and confirms against that inventory (`## Confirmation`),
never against the bare word `clean` or `rebuild`.

A container belongs to one profile, so both operations act on the profile the
operator names with `PROFILE=<name>`, and this skill puts it on every target it
states. The profile owns the container `general-dev-<name>`, the workspace
volume of the same name, the Claude state volume `general-dev-<name>-claude`,
and its two VS Code volumes `vscode-server-general-dev-<name>` and
`vscode-extensions-cache-general-dev-<name>`;
`docs/profiles.md`'s Selecting a profile section lists them, and this skill
does not restate what each holds. `make clean PROFILE=<name>` already refuses
when the workspace holds unpushed work, or, with no container, when a workspace
volume is left
that nothing has looked at, and `make rebuild PROFILE=<name>` already refuses,
before anything is destroyed, when the build prerequisites fail or a volume
with the name of the Claude state volume cannot be kept (`## Guards`);
this skill re-implements none of these refusals, since doing so would be
exactly the duplicated primitive Section 3 forbids. What the two targets
cannot do on their own is say why each guard exists, what the override that
lifts it gives up,
and what the alternative costs: one push from inside the container, or one
commit and push of `.devcontainer`, neither of which loses anything. This
skill states the commits or the diff it found, the exact command that
resolves it, and exactly what the override would discard, and it never sets
an override itself: an override is a decision only the operator makes, in their
own shell, after being told what it costs.

Scope is container-level only (`## Scope`): the two operations this skill runs
destroy or replace a container, its private volumes and its image, never an AWS
resource. Destroying an *instance* is a `terragrunt destroy` behind a Section
4.4 phase gate that a request to "tear it all down" could also mean; this skill
states that boundary explicitly rather than silently acting at the smaller,
container-only scope it can actually reach.

Verification closes every run (`## Verification and report`): after the
operation, this skill re-reads state with the same primitives `## Inventory`
already used and reports success only from that fresh reading, never from
`rdc_clean`'s or `rdc_build`'s own exit code. Section 4.2.2 forbids reporting
success from an action that did not verify, and a clean that left a volume
behind is exactly the case where the exit code and the truth disagree.

## Invocation map

- Inventory and pre-flight
  - What this skill runs: `make status`, `make check PROFILE=<name>`, and, when
    the request is a rebuild, `make build PROFILE=<name>` against the
    already-existing container
  - Confirmation: None: reads and a harmless refusal (`## Inventory` step 4).
    For a profile that pins a `tool_ref` the rebuild pre-flight also resolves
    the ref against origin and writes the tool cache (`## Guards`), and it
    still changes no container, volume or image.
- Inventory across engines
  - What this skill runs: `make status ALL=1` and `make check ALL=1`
  - Confirmation: None: reads, one engine after the other, fail-fast on the
    first engine that cannot answer.
- Tear down
  - What this skill runs: `make clean PROFILE=<name>`
  - Confirmation: Confirmation, always (`## Confirmation`).
- Tear down the fleet
  - What this skill runs: `make clean ALL=1 CONFIRM=destroy`
  - Confirmation: Confirmation, always, and the make-level gate enforces it:
    without `CONFIRM=destroy` the target refuses and states the exact confirming
    command. `ALLOW_UNPUSHED=1` still separately bypasses each container's
    unpushed-work guard. `ALL=1` takes every container of the project on every
    engine and refuses `PROFILE` beside it.
- Rebuild in place
  - What this skill runs: `make rebuild PROFILE=<name>`
  - Confirmation: Confirmation, always.
- Rebuild for a changed selection
  - What this skill runs: `make rebuild PROFILE=<name>`
  - Confirmation: Confirmation, always, the same gate as rebuild in place. A
    change to the profile's `bundles` or `tool_ref` is a reason to rebuild,
    since a push cannot change what a container was built with, and
    `make profile-diff PROFILE=<name>` prints it as needing a rebuild. A
    container built before bundles were recorded, which is one of any release
    before 2.0.0, records no bundles and prints `~ bundles (not recorded)`, so
    its first rebuild records them once. That rebuild removes the container and
    its workspace volume and keeps the Claude state volume, and the
    `make check PROFILE=<name>` of the inventory runs first
    (`docs/environment-setup.md`, A container built before bundles were
    recorded).
- Rebuild from scratch
  - What this skill runs: `make build-no-cache PROFILE=<name>` or
    `make rebuild-no-cache PROFILE=<name>`
  - Confirmation: The same confirmation gate as rebuild: both replace the
    container and its image, and are for when a feature or base image changed
    (`make help`'s own BUILD lines).
- Leftovers of a checkout from before profiles
  - What this skill runs: `make list-leftovers`, and, on the operator's
    confirmed request, `make clean-leftovers CONFIRM=destroy`, with `ALL=1`
    for either to sweep every engine
  - Confirmation: Confirmation, always, taken against what
    `make list-leftovers` prints, which names each container and volume with
    the command that removes it. A container of another project's name is
    listed and removed by nothing this skill runs; a branch-keyed volume
    nothing mounts is removed only with `ALLOW_UNPUSHED=1`, which this skill
    states and never sets
    ([Upgrading from before profiles](../../../docs/environment-setup.md#upgrading-from-before-profiles)).

## Inventory

Before asking anything, this skill reads state through the Section 3.3
primitives, reusing `make status` (`rdc_status`) as it stands rather than
re-deriving the container id, its image or its volumes a second way:

1. **Does a container exist at all?** `make status` reports `Container` as
   `none, create one with: make build PROFILE=<name>` exactly when
   `rdc_container_ids` finds none for the selected profile. When it does, this
   skill states there is no container to destroy, and then reads what the
   profile may have left, because a real `make clean PROFILE=<name>` goes on
   to its own no-container branch (`rdc_remove_orphans`): it refuses to remove
   an orphaned workspace volume, named by the selection's `WORKSPACE_VOLUME`,
   unless `ALLOW_UNPUSHED=1` is given, since the unpushed-work guard runs
   inside a
   container and nothing has looked at what that volume holds, and, for a clean
   only, it removes an orphaned Claude state volume named by `CLAUDE_VOLUME`
   and the profile's orphaned VS Code volumes named by `VSCODE_SERVER_VOLUME`
   and `VSCODE_EXTENSIONS_VOLUME` without asking (a rebuild keeps them). This
   skill reads the names with
   `docker volume ls`, states which of them exist, and treats an existing
   workspace volume as the first guard of `## Guards` unresolved, rather than
   reporting only the container's own absence. A profile owns one container on an
   engine, so `make status` prints one block per container of the project and
   names the `Profile` that built each; this skill cannot name a single
   container, image and volume set for `## Confirmation` until `PROFILE=<name>`
   names the profile whose container is meant, the same requirement
   `rdc_require_container` already enforces for `rdc_clean` itself, reused here
   rather than a second resolution scheme.
2. **What will be destroyed.** Once a container exists, `make status`'s own
   `Container`, `Image` and `Volumes` lines are this half of the inventory
   as-is: the `Volumes` line is already the *private* volumes alone, since
   `rdc_project_volumes`, the function `rdc_status` calls to build it, already
   excludes every name in `SHARED_VOLUMES` (default `minikube-config vscode`,
   overridable, never hardcoded here) and every mount under
   `VSCODE_SERVER_DIRNAME` (default `.vscode-server`). This skill states the
   three exactly as `make status` reports them: the container (name, state), its
   image (the project-specific tag `docker inspect --format '{{.Config.Image}}'`
   reports, never the cached base layer), and its private volumes. Two of those
   private volumes are the profile's own: the workspace volume, which holds the
   clone every repository of the workspace lives in, and the Claude state volume
   `general-dev-<name>-claude`, labeled `devcontainer.persist=claude`, which
   holds Claude's login and its history. The inventory names the Claude volume
   on its own line, because it is destroyed by a clean and survives a rebuild,
   and an operator who asked for a rebuild expects the login and the history to
   survive.
3. **What will survive.** The shared volumes `SHARED_VOLUMES` names and the
   cached base image `CLONE_IMAGE` (default
   `mcr.microsoft.com/devcontainers/base:ubuntu`) are not re-inspected, since
   nothing in `## Guards` or `rdc_clean` ever destroys either one. The image of
   the container is itself kept when another container still runs from it, and
   not removed when the engine does not hold it ([Full
   teardown](../../../.devcontainer/remote-docker/README.md#full-teardown)). For
   a rebuild, every volume carrying the `devcontainer.persist` label (the Claude
   state volume) survives too, and the rebuild says so when it runs. This
   matches what the two targets' lines in `make help` state: clean destroys
   "the container, its private volumes (Claude state included) and its image",
   and rebuild is "clean, then build, keeping the Claude state volume".
4. **Guard pre-flight, before confirmation is ever asked.** With a container
   confirmed present, this skill also runs `make check PROFILE=<name>`
   (`rdc_check`) as part of this same inventory read, the identical reuse
   `gd-env-doctor`'s own "Container state" finding already makes of this
   primitive, rather than waiting for `rdc_clean`'s own internal call to
   discover the same guard later. The check runs the same workspace guard on
   every engine, the local one included, and starts a stopped container to do
   it. A non-empty result here, a repository with uncommitted changes, a branch
   with no upstream, a commit no remote has, a stash or a tag no remote ref
   contains, is `## Guards`' first guard failing, reported and stopped on
   before confirmation is ever asked, since there is nothing left to
   responsibly confirm destroying while that guard is unresolved; so is a
   workspace the guard could not inspect, which is never read as clean. When
   the requested operation is a rebuild, this skill also pre-flights
   `## Guards`' second guard here, before confirmation, using the technique
   `## Guards` describes; when the requested operation is a clean, that second
   guard is never pre-flighted, because `rdc_clean` never reaches it either
   (`## Guards`).

## Confirmation

Confirmation is required for both a clean and a rebuild, unconditionally;
Section 4.2's own roster entry reads "Asks: Confirmation, always." It is taken
against the inventory `## Inventory` just built: the container, its private
volumes and its image named individually as what will be destroyed, and the
shared volumes and base image named as what will survive, not the bare word
`clean` or `rebuild` on its own. The Claude state volume is named on its own
line either way: destroyed when the operation is a clean, kept when it is a
rebuild. A confirmation given against a list the operator can check against what
they actually expect to be running is informed in a way a confirmation given
against a verb never is.

No default answer exists. An empty response, a bare press of return, or an
answer that is not an unambiguous affirmative is treated exactly as a decline,
never as consent; this skill never proceeds on silence or on anything it cannot
read as a clear "yes." On decline or on an unclear answer, this skill runs
neither `make clean PROFILE=<name>` nor `make rebuild PROFILE=<name>`, reports
plainly that nothing was destroyed, and the inventory already read in
`## Inventory` remains the current, unchanged state of the machine.

Confirming does not itself pass an override. If, once confirmed, the target this
skill runs still refuses on one of `## Guards`' guards (a guard `## Inventory`
step 4 could not pre-flight, or one whose state changed between the inventory
read and the run), this skill reports that refusal exactly as `## Guards` states
it and stops; it never retries the same run with an override substituted in on
the operator's own behalf.

## Guards

Both operations this skill runs are gated by the guards that the two override
entries of
`make help` name, each by the one variable that lifts it: "Build with unsaved
changes, deliberately" (`ALLOW_UNSAVED=1`) and "Proceed past an unpushed-work
guard" (`ALLOW_UNPUSHED=1`) (`Makefile`'s `OPTIONS` section, spec Section
14.1). This skill sets an override on none of them,
ever; every remedy below is stated to the operator, who runs it themselves. The
first guard runs on every engine and has no local/remote split. The second
guard's build prerequisites also run on every engine; a remote engine adds the
checks of an origin clone, which `rdc_build_prereqs` branches on through the
`rdc_backend` result (spec Section 3.3), and this skill resolves that result no
differently than the target it is about to run.

- Work that exists nowhere else, in every repository of the workspace:
  uncommitted changes, a branch with no upstream, a commit no remote ref
  contains (a detached HEAD included), a stash, and a tag no remote ref contains
  - Protects: Commits or changes made from inside the container (an editor
    session, or a terminal opened with `make exec PROFILE=<name>`) that exist
    nowhere else, found by `rdc_check_one` whenever `rdc_clean_one` runs it, for
    a clean on its own and for a rebuild's own leading call to `rdc_clean`. It
    runs on every engine, the local one included: a local container holds its
    own clone in a volume, so its work is as unrecoverable as a remote
    container's. The check is `workspace-guard`
    (`python3 -m devcontainer_config.cli workspace-guard`), which sends the guard
    module's source to `python3 -` inside the container on standard input, so
    the container's own checkout version never decides what runs. It treats a
    directory or a file named `.git` as a repository, so worktrees and
    submodules count, walks every one under the workspace including `repos/*`,
    and reports each finding with the repository's path and never with file
    contents. A bare clone behind a gitfile (`repos/<name>/.bare` with a
    `repos/<name>/.git` that holds `gitdir: ./.bare`) is read through its
    branches and its `HEAD`, with no status since it has no work tree, and its
    `.bare` folder, like the folder of a clone made with `--separate-git-dir`,
    is not reported on its own. What that folder holds besides its `.git`, its
    git directory and the repositories in it, at any depth, is reported as
    `UNCOMMITTED`, since no repository tracks it (a link is an entry and is not
    followed, and a folder that holds only empty folders is not reported), and a
    file beside a nested repository is named by its path from that folder. A
    `.git` that is a folder or a symlink to one, which git reads as bare (a
    clone whose `core.bare` is true), is not read, and ends the guard with
    status 2. A bare repository that no gitfile under the workspace names as its
    git directory is reported as `UNCHECKED` (the `.git` of a linked worktree
    names a folder inside it, which does not count), since what it holds is
    never called pushed: the report says the guard cannot look inside it, to
    look at it by hand (it may be the git directory of a clone made with
    `--separate-git-dir` whose work tree is not in the workspace), and that
    `ALLOW_UNPUSHED=1` skips the guard. A workspace with no repository, or one
    the guard
    could not read or inspect (exit status 2), is an error and never a pass: the
    target refuses it, and only `ALLOW_UNPUSHED=1` goes on. The guard sees the
    clone in
    the container only. Unless the profile pins a `tool_ref`, the local seed
    carries the checked-out branch, so a branch that is only on the Mac is not
    in the container and is not flagged.
  - With no container: the guard runs inside a container, so a workspace
    volume that is left is not looked at. `rdc_remove_orphans` refuses to
    remove it for a clean or for a rebuild unless `ALLOW_UNPUSHED=1` is given,
    and
    `rdc_build` refuses to build while it exists. A volume whose
    `devcontainer.persist` label is not the expected one (none on a workspace
    volume, `claude` on the Claude state volume) is never removed, with
    an override or without it, and a build refuses a volume with the name of the
    Claude state volume that lacks the label before it keeps it, as a clean and
    a rebuild refuse it before they remove anything, whatever any override
    says, and
    a rebuild asks the same while a container exists (`docs/devcontainer.md`, A
    volume with no container). The Claude state volume holds Claude's login and
    its history, and no work that exists nowhere else, so a clean removes it
    without asking.
  - Satisfied properly by: Push from inside the container, from each repository
    the finding names: `make exec PROFILE=<name>` (a shell as the container
    user; with no terminal, `make exec PROFILE=<name> CMD='<command>'` runs one
    command, see `docs/devcontainer.md`, A shell or one command in the
    container), then `git push` there (a branch with no upstream needs
    `git push -u origin <branch>`), the remedy `rdc_check_one` states. With no
    container there is nothing to push from, so the operator looks at the left
    volume on the engine before deciding on `ALLOW_UNPUSHED=1`.
  - What `ALLOW_UNPUSHED=1` discards: `rdc_clean_one` never even calls `rdc_check_one`
    under `ALLOW_UNPUSHED=1`, so whatever the guard would have listed is discarded
    unseen: the uncommitted changes, the branches with no upstream, the
    commits no remote has, the stashes and the tags no remote ref contains, in
    every repository of the workspace, and, with no container, everything in the
    workspace volume that is left.
- Build prerequisites that a rebuild checks before anything is destroyed
  - Protects: The guarantee that the container's own configuration matches what
    git records, checked by `rdc_build_prereqs`, which `rdc_build` calls and
    which `rdc_rebuild` also calls directly, before `rdc_clean` ever runs, the
    same order the rebuild line of `make help` already promises:
    "Prerequisites are checked before anything is destroyed". Everything the
    build then needs is read first: the tools, `shell.env` on every engine
    whose container reads the seeded copy (local, ssh and ec2), and the
    override configuration. Every engine seeds
    the workspace from a clone, which carries commits and not the working tree,
    so an uncommitted edit under `.devcontainer` is read by the build from this
    machine but is not in the container's clone, and nothing on origin would
    reproduce it. The refusal lists each path, and a file marked `??` that no
    current release makes is read by nothing, so it is deleted. A remote
    engine clones origin, so its prerequisites also require that this
    checkout's branch exists on origin, that no commit of it is missing there,
    and that an origin remote and this machine's credential for it exist. A
    profile that pins a `tool_ref` has neither of those two checks of this
    checkout's `.devcontainer` and branch, since the build reads the export of
    the ref and clones origin at it on every engine; its prerequisites are the
    ones listed in `docs/devcontainer.md`, A pinned `tool_ref`. The
    selection adds one more refusal of its own: a profile folder with
    uncommitted changes or commits that are not pushed, because the container
    records the profile ref it was built from. Never reached by a clean on its
    own, since `rdc_clean` never calls `rdc_build_prereqs`.
  - Satisfied properly by: Commit and push the `.devcontainer` change before
    rebuilding, push this machine's own branch (`git push origin <branch>`) for
    a remote engine, and commit and push the profile folder in the profiles
    repository, per the remedy each refusal states.
  - What each override discards: `ALLOW_UNSAVED=1` skips the check of
    `.devcontainer` and the selection's own refusal, so the rebuilt container is
    built from `.devcontainer` content that exists only on this operator's own
    machine and from a profile file whose ref does not describe it, with nothing
    in git able to reproduce either. `ALLOW_UNPUSHED=1` skips the check for the
    commits of this checkout that origin lacks (for a profile that pins no
    `tool_ref`), so they are built in by no clone anywhere. Each refusal names
    its own variable and no other
    (`docs/devcontainer.md`, What each override skips).

For a rebuild, this skill pre-flights the second guard in `## Inventory` step 4
by invoking `make build PROFILE=<name>` against the already-existing container
before ever asking for confirmation: `rdc_build` runs `rdc_build_prereqs` first
and its own already-exists refusal second, so on an existing container this
call either surfaces the same guard `make rebuild PROFILE=<name>` would have
hit, or refuses harmlessly with `rdc_build`'s own "already exists on this
engine" message once the guard passes, never building a second container and
never destroying anything either way. The same `make build PROFILE=<name>` call
can also surface a missing prerequisite unrelated to the guards
(`rd_require_cmd`: the devcontainer CLI, git or python3 absent; a build needs
no jq); this skill reports that condition the way Section 4.1.4's own table
already does for "Missing prerequisite," never mistaking it for one of the
guards above.

For a profile that pins a `tool_ref`, that same call is not only a read.
`rdc_build_prereqs` asks the resolver for the ref once
(`rdc_resolve_tool_ref`), which is a call to origin that fetches into
`TOOL_CACHE_DIR`, writes the export of the ref there and waits for up to
`TOOL_RESOLVE_TIMEOUT` seconds (`docs/environment-files.md`, The tool cache).
It changes no container, volume or image, so the confirmation is still not
asked for it, and it can refuse with the resolver's own text: the ref is not on
origin, is a branch or a commit without `DEV=1`, is a tag that is not a release
tag without `DEV=1`, or is older than the oldest release this tool builds from.
It can also refuse for a prerequisite of a pinned build that this machine lacks
(`docs/devcontainer.md`, A pinned `tool_ref`). This skill states such a refusal
unchanged, as a missing prerequisite and not as one of the guards, waits for the
operator to fix it, and never sets `DEV=1` or an override on the operator's
behalf.

## Scope

This skill destroys container state only: the container, its private volumes and
its image, exactly what `## Inventory`'s destroyed list names, never an AWS
resource. Destroying an *instance* is a separate operation, a
`terragrunt destroy` run against `remote-instances/<name>/`, gated behind
GATE-DESTROY (Section 4.4): "Operator confirms, and the volume holds no unpushed
work." This repository's own real-hardware acceptance work (`E6-F3-S3-T2`) names
that same two-part requirement `PRECHECK-DESTROY` and requires recording both
conditions, the confirmation and the work-loss check run and found clean
*before* the confirmation is even requested, verbatim in that task's own
`## Comments`; that recording is a human operator's and that task's own
responsibility, never something this skill decides or records on the operator's
behalf. `terragrunt destroy` belongs to that work, not to this skill: this skill
runs no Terragrunt command of any kind and reaches no Section 4.4 gate itself
(`## Failure semantics`).

When a request is ambiguous between the two ("tear it all down" could mean
either), this skill states the boundary above and asks which is meant, rather
than silently acting at the smaller, container-only scope it can actually reach.
The same "no default answer" rule `## Confirmation` states for destruction
applies here too: an unclear answer to which scope was meant is not read as
consent to the container-only meaning by default.

## Verification and report

After a clean or a rebuild runs, this skill re-reads state with the same
primitives `## Inventory` used and reports success only from that fresh reading,
never from `rdc_clean`'s or `rdc_build`'s own exit code. `rdc_clean_one`'s own
trailing `rd_ok "torn down ...; volumes removed: ...; kept: ..."` names the
volumes it removed and the ones it kept, and is printed once every removal call
above it (`rd_docker rm -f`, `rd_docker volume rm`, `rd_docker rmi`) itself
returns zero; what a zero exit there cannot rule out is exactly Section 4.2.2's
own condition: a docker call that exits zero while the resource it targeted is
still reachable a moment later (a stale reference, a race with something else
recreating a volume of the same name). This skill's own fresh `make status`
after the run is what actually closes that gap, the same reason
`gd-container-local`'s own `## Verification` section already gives for never
trusting a target's exit code alone: a re-read after the fact is not redundant
with what the target itself claims.

- **After `make clean PROFILE=<name>`:** the fresh `make status` must show no
  container for the profile, and no orphaned workspace volume and no orphaned
  Claude state volume either (mirroring `rdc_clean`'s own orphan-volume branch).
  The Claude state volume is gone: a fresh `docker volume ls` read for the
  profile's `-claude` name finds nothing. The survived half is confirmed by that
  same fresh read still naming the `SHARED_VOLUMES` volumes; the base image needs
  no separate check, since nothing in `## Guards` or `rdc_clean` ever removes a
  cached layer, only the one image tag the destroyed container used, and not
  that one while another container runs from it.
- **After `make rebuild PROFILE=<name>`:** the fresh `make status` must show a
  new container, built from the same image and configuration `## Inventory` read
  before this run started, and the Claude state volume must be the same one
  `## Inventory` named, not a new empty one: a rebuild keeps it, and the Claude
  login with it. `rdc_build`'s own trailing `rdc_status` call already prints this,
  but this skill performs its own read anyway rather than relying on that call,
  for the identical reason stated above. The workspace volume is a new clone, so
  anything that lived only in the old one is gone, which is what the first guard
  exists to prevent.
- **When the fresh read disagrees**: an artifact `## Inventory` named as
  destroyed is still present after the operation reported success, this skill
  reports the artifact that survived and the exact command that removes it, and
  does not report the teardown as complete. This is Section 4.2.2's own rule
  ("report the action, the verification that failed, and what state the machine
  is now in. Never retry silently") applied to the one condition this document's
  own Error Handling Contract names for it.

## Failure semantics

- A precondition check fails: Both guards in `## Guards` are this skill's own
  precondition checks. The unpushed-work guard is pre-flighted during
  `## Inventory` before confirmation is ever asked, for both operations; the
  build prerequisites are pre-flighted during `## Inventory` too, but only when
  the requested operation is a rebuild, using the `make build PROFILE=<name>`
  technique `## Guards` states. On either guard's failure at any point
  (pre-flight or the target's own later, identical check): stop, list the
  commits or the `.devcontainer` diff, name the exact remedy, state exactly what
  the override would discard, and never set an override on the operator's
  behalf. No
  confirmation is asked while a guard is unresolved, and
  `## Verification and report` never runs.
- An action the skill took did not verify: After a clean or a rebuild runs, this
  skill re-reads state (`## Verification and report`) and reports success only
  from that fresh reading. When the fresh read finds an inventoried artifact
  still present, this skill reports the artifact that survived and the exact
  command that removes it, and does not report the teardown as complete; nothing
  is retried silently a second time.
- A step needs the operator (SSO, `sudo`, a key): Every dispatch case this skill
  uses (`check`, `build`, `clean`, `rebuild`) is itself gated on
  `rdc_require_docker` before running; an unreachable engine there reports the
  same diagnosis `rd_engine_diagnosis` produces (Section 3.1), and this skill
  states it unchanged: an operator action (start the engine), waited on, then
  re-verified with a fresh `make status` before this skill's own inventory
  proceeds, never assumed to have succeeded. A remote rebuild's own
  `rdc_ensure_secrets_current` step needs a valid cloud credential on the azure
  and gcp kinds, whose store copy of `shell.env` it refreshes; a failure there
  is reported and waited on the same way (the kind's sign-in remedy), before
  `rdc_clean` or `rdc_build` ever run. Within
  `## Guards` itself, the operator action a guard names is pushing from inside
  the container, pushing this machine's own branch, or committing and pushing
  `.devcontainer` or the profile folder; each is stated exactly, waited on, and
  never assumed to have succeeded; the operator resolves it and re-invokes this
  skill for a fresh inventory and pre-flight rather than this skill polling or
  retrying on its own.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  creates and destroys no AWS resource and runs no `terragrunt apply` or
  `terragrunt destroy`. GATE-DESTROY governs instance destruction, which
  `## Scope` places entirely outside this skill; a request meaning that instead
  is told the boundary and asked which was meant, rather than this skill
  silently proceeding at the smaller scope it can actually reach.
- An answer fails validation: The confirmation is the one thing this skill ever
  asks (Section 4.2's own roster entry: "Asks: Confirmation, always"). Anything
  other than an explicit, unambiguous affirmative (silence, an empty answer, an
  ambiguous one) is treated as a decline, never as consent (`## Confirmation`).
  This is also this document's own Error Handling Contract entry for a declined
  or ambiguous confirmation, and it is reported the same way the entry below
  states.
- The operator aborts: Whether by an explicit decline, an unclear answer, or
  aborting mid-interaction before a decision is reached, this skill runs neither
  `make clean PROFILE=<name>` nor `make rebuild PROFILE=<name>`: it reports that
  nothing was destroyed, and the inventory already read in `## Inventory`
  remains the current, unchanged state of the machine, verified against a fresh
  `make status` read matching the one taken before confirmation was asked.

## Related specifications

- Section 4.2, `repos/spec/devcontainer-platform.md`: gd-container-lifecycle's
  own roster entry, quoted in this document's introduction, and the interaction
  contract every skill obeys.
- Section 4.2.2: the failure-semantics table this document's own
  `## Failure semantics` list instantiates.
- Section 4.1.4: the error handling contract for "Unpushed work in a volume"
  (exit 1, the commits and the push command to run inside the container), the
  exact shape `rdc_check`'s own remedy already follows (`## Guards`).
- Section 4.4: `GATE-DESTROY`, the two-part requirement (`## Scope`) this skill
  never reaches itself, and the phase-gate rule that an agent reaching a gate
  stops, presents the evidence, and never self-approves.
- Section 3.3: `rdc_backend`, `rdc_container_ids` and `rdc_require_container`,
  the primitives `## Inventory` and `## Verification and report` reuse rather
  than resolving container state a second way.
- Section 14.1: the two override entries of `make help`, `ALLOW_UNSAVED=1` and
  `ALLOW_UNPUSHED=1`, and the guards each proceeds past,
  which `## Guards` names.
- `docs/profiles.md`: how a profile selects its container and volumes, and the
  refusal of a profile folder with unsaved changes.
- AC-2.1 (Section 2) and AC-3.1 (Section 3): no goal accepted on inspection
  alone, and no primitive in `## Inventory`, `## Guards` or
  `## Verification and report` reimplemented rather than reused.
- AC-4.4 (Section 4.4): no autonomous run performs a `terragrunt apply` or
  `terragrunt destroy` without a recorded gate confirmation; this skill performs
  neither, ever, per `## Scope` and `## Failure semantics`.
