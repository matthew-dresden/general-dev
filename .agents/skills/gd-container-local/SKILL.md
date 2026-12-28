---
name: gd-container-local
description: >-
  Diagnoses the state of one profile's container (delegating engine
  reachability to gd-instance-list, whose local-against-remote rdc_backend
  selection stage 2 simply inherits, then reading rdc_container_ids and
  rdc_require_container itself), then builds, starts, restarts or reopens it as
  the state calls for, verifying every action by re-reading state afterward
  rather than trusting a target's exit code; asks nothing and destroys nothing.
---

# gd-container-local

Section 4.2's own roster entry gives `gd-container-local` the shortest
definition of the nine skills: it asks "Nothing"; it "Diagnoses state, then
builds, starts or reopens as appropriate"; and it ends by "A running container".
A developer who has to know whether a container exists, whether it is stopped,
and whether the image behind it is stale before choosing between
`make build PROFILE=<name>`, `make start PROFILE=<name>`,
`make restart PROFILE=<name>` and `make reopen PROFILE=<name>` is carrying state
the machine already holds; this skill reads that state and picks, the
skill-layer equivalent of the `make up PROFILE=<name>` target that already
exists for exactly this purpose.

A container belongs to a profile. `PROFILE=<name>` names the profile whose
container this skill acts on, and the skill passes it on every target it runs;
the container, its volumes and its engine all follow from the profile, so this
skill takes no container name and no engine of its own. A build clones
general-dev into the profile's own volume (this checkout on the local engine,
origin at the ref when the profile sets `tool_ref`) and then pushes what the
profile declares; `docs/devcontainer.md` describes the build, and this skill
does not restate it.

Diagnosis happens in two stages, in this order, because the order is what keeps
a failure's message pointed at its real cause: building against an engine that
does not answer produces a failure naming the build rather than the engine,
sending the developer to the wrong remedy. Stage 1 delegates the engine's own
reachability, disk and configuration validation to `gd-instance-list`; stage 2,
reached only once that delegation reports clean, reads the container itself
through the Section 3.3 primitives named below. This skill never re-implements a
check `gd-instance-list` already owns (Section 3's "DO NOT reinvent"
prohibition) and never restates one of its thirteen `## Checks` items or its own
`## Verdict` list here; a delegated failure is carried forward as engine's own
message and remedy, unchanged, never paraphrased.

This skill takes exactly four actions (build, start, restart and reopen) and
never a fifth. It never destroys or replaces existing state: a clean, a rebuild
and either `--no-cache` variant stay behind the confirmation the
`gd-container-lifecycle` skill that Section 4.2's roster defines, and that
E4-F3-S1-T2 authors, owns rather than something this skill decides on the
developer's behalf. Section 4.2's own interaction contract governs every step
below that this skill cannot perform itself: "Where a skill cannot act itself, it
states the exact command, waits, then verifies the result before continuing.
Nothing is assumed to have worked." Section 4.2.2's failure semantics, common to
every skill in this plugin, are instantiated for this skill's own five
conditions in `## Failure semantics` below.

## Diagnosis

**Stage 1, the engine.** Invoke `gd-instance-list`. When its verdict reports
anything other than a clean pass, whether a failing check, a warning that still
let it complete, or no verdict at all because the invocation itself did not
produce one, stop immediately. Print the failing check's message and remedy
exactly as `gd-instance-list` phrased them, and state plainly that no target in
`## Invocation map` was attempted, naming all four so the developer knows none of
the build, the start, the restart or the reopen ran. Stage 2 below never runs
until stage 1 reports a clean pass, because every stage 2 read (`docker ps`,
`docker inspect`, an exec into the container) needs the same reachable engine
stage 1 already confirmed; a second reachability probe here would be exactly the
duplicated check Section 3 forbids.

**Stage 2, the container.** Which backend stage 2 reads against is not
re-resolved here: `rdc_backend` is the same local against remote rule
`gd-instance-list`'s own procedure already applied to select the active docker
context in stage 1, so stage 2 simply acts on whichever context is active when
stage 1 finished. Read the container itself with the remaining Section 3.3
primitives (`.devcontainer/remote-docker/container.sh`) in this order, so an
absent container is read as a normal, actionable state rather than as a failure:

1. `rdc_container_ids` first. On a zero exit it lists the docker ids carrying the
   `label=devcontainer.project=general-dev` filter (the pinned project name,
   `repo.PROJECT_NAME`), narrowed to the `devcontainer.profile=<name>` label of
   the profile `rdc_ps` selects, on the engine that profile names, and returns an
   empty result rather than an error when none exist; that empty-on-zero-exit
   result is `## Invocation map`'s "no container" entry. `rdc_container_ids` is
   not itself
   infallible: it calls `rd_docker` (`lib.sh`), which translates a non-zero
   `docker` exit through `rd_run`'s own translation step into
   `rd_docker_failed`/`rd_fail` rather than returning it silently, and
   `rdc_require_container` guards the identical call with
   `ids="$(rdc_container_ids)" || exit $?` precisely because it can fail. This
   skill treats the two outcomes differently: an empty result on a zero exit is
   the normal "no container" state above; a non-zero exit is reported as a
   failure, exactly as `rdc_require_container` treats it, never read as "no
   container" and never routed to a build. `rdc_require_container` is
   deliberately not called at this point even though it already carries this same
   guard, because its own contract is also to fail fast when nothing exists, its
   own remedy naming `make up PROFILE=<name>` or `make build PROFILE=<name>`;
   calling it here would turn the normal, addressable "no container yet" state
   into a fatal early exit instead of a decision.
2. Once `rdc_container_ids` reports at least one id, `rdc_require_container`
   resolves to exactly one, selecting by the `PROFILE=<name>` label exactly as it
   does for every other target: a profile that matches nothing, or more than one
   id for it, is `rdc_require_container`'s own failure, reported unchanged
   (`## Failure semantics`, "a step needs the operator"). The profile names its
   engine, so on a remote backend the instance every target in
   `## Invocation map` is run against is the one the profile's `engine` field
   names, which stage 1's `gd-instance-list INSTANCE=<name>` invocation resolved;
   this skill resolves an instance once, at stage 1, never twice.
3. With one id resolved, its docker-reported status decides running against
   stopped: `rdc_start`'s own comparison is the precedent this skill reuses
   rather than inventing a second state vocabulary: `state = "running"` is
   running, anything else (`created`, `exited`, `paused`, `restarting`, `dead`)
   is stopped, because that is the exact two-way split `docker start` itself
   already treats as idempotent against and non-idempotent against.
4. When docker reports the container running, this skill probes it with
   `rdc_exec_probe <id> true`. `rdc_exec_probe` calls `docker exec` directly, with
   none of the fail-fast translation `rd_docker` applies, which would turn a
   non-zero exit into a diagnosed engine failure rather than a value this skill
   could inspect, so a non-zero exit is returnable, which is the entire reason a
   probe wants it. It is the same choice the git-credential probe makes. The
   probe returning is "running and answering"; the probe failing (a non-zero exit
   from the exec itself, not from `true`, which never fails on its own) is
   "running but not answering", a wedged container, the exact condition the
   restart line of `make help` names: "Restart in place. Fixes a wedged container
   without rebuilding anything."

Whenever a container already exists (stage 2 step 2 resolved one), this skill
also reports whether the image behind it is stale, that is whether the
Dockerfile, the core features of `.devcontainer/devcontainer.json` or a bundle
file under `.devcontainer/bundles` has changed since that image was built. No
primitive in this repository computes that comparison today; this skill reports
it as `NOT RUN`, naming that no `rdc_*` function of this name exists yet, the
same convention `gd-instance-list` and `gd-env-doctor` already use for a probe
that has no owner. A change to the profile's own `bundles` or `tool_ref` is not
part of that comparison: the container records both, and
`make profile-diff PROFILE=<name>` prints a difference as needing a rebuild,
which this skill passes on and never acts on. A stale image is never
acted on by this skill: rebuilding replaces the container and its volumes, which
is the destructive path `## Invocation map` never takes, and which the
confirmation of the `gd-container-lifecycle` skill that Section 4.2's roster
defines, and that E4-F3-S1-T2 authors, governs instead.

## Invocation map

The engine is the profile's: `PROFILE=<name>` names the profile, and the
profile's `engine` field names the engine, so two terminals each acting on a
profile of their own drive two engines at once without switching the
machine-wide docker context, the `flow: ENGINE multi-engine addressing` flow of
`docs/skills.md`'s Flows section. An `ENGINE=` beside `PROFILE` is accepted only
when it names the engine the profile names, and refused otherwise. `ENGINE=`
chooses an engine only for a read that takes no profile, such as `make status`.

Every target below takes `PROFILE=<name>`, the profile whose container it
creates or acts on, like every target that acts on a container.

One entry per state stage 2 can observe, mutually exclusive and covering every
combination of container present or absent and running or stopped:

- No container exists for the profile on the active backend
  - Target: `make build PROFILE=<name>`
  - Reason: Nothing to reuse or resume; this is the one state in which
    `rdc_build`'s own already-exists guard cannot fire. The build clones
    general-dev into the profile's own volume, so on the local engine the commits
    of this checkout travel into the container, unless the profile sets
    `tool_ref`, which clones origin at that ref on every engine. That build
    asks more of this machine, the local engine included, and resolves the ref
    once before it makes anything (`docs/devcontainer.md`, A pinned `tool_ref`).
    A refusal there is the target's own: this skill states its text and the
    command it names, waits, and never sets `DEV=1`. A profile built with
    `DEV=1` needs `DEV=1` on every later `up` and `reopen`, so the operator adds
    it to those too. The target ends by pushing what the profile declares.
- A container exists and is not running
  - Target: `make start PROFILE=<name>`
  - Reason: Resumes the same container against the same image with no re-clone
    and no rebuild, exactly as the start and stop line of `make help` states:
    "Start or stop the container. The checkout survives either way."
- A container exists, is running, and answers the stage 2 probe
  - Target: `make reopen PROFILE=<name>`
  - Reason: Nothing is left to build or start; the editor attaches to the
    container, which `reopen` does by the container's name and engine on every
    engine. For a profile that sets `tool_ref` it first resolves the ref against
    origin, so it asks of this machine what a pinned build asks
    (`docs/devcontainer.md`, A pinned `tool_ref`): git, python3, `timeout` and
    an origin that answers. It refuses a password in the URL of origin, and a
    URL of origin that is not usable, before a window opens, and says to run
    `git remote set-url origin ...`, with no `make` command: the resolver's own
    messages say what is wrong with the ref or the URL. The refusals of the call
    around it come before a window opens too and name
    `make reopen PROFILE=<name>`. They are a `TOOL_RESOLVE_TIMEOUT` that is not
    a whole number of seconds, a machine with neither `timeout` nor `gtimeout`,
    and a call that does not finish in time or does not answer.
- A container exists, is running, but does not answer the stage 2 probe
  - Target: `make restart PROFILE=<name>`
  - Reason: The docker-reported state and the container's own responsiveness
    disagree. Restarting in place resolves a wedged container without rebuilding
    anything, never destroying the volume a rebuild would.

No fifth state exists to fall through unhandled: stage 2 step 1 splits absent
from present, step 3 splits present into running and not running, and step 4
splits running into answering and not answering, so every path through stage 2
lands on exactly one entry above.

## Verification

Section 4.2.2's rule for every skill in this plugin ("An action the skill took
did not verify: report the action, the verification that failed, and what state
the machine is now in. Never retry silently") is this skill's central
obligation, because its whole job is choosing and running one of four targets.
After running the target `## Invocation map` chose, this skill re-reads container
state with the same stage 2 primitives (`rdc_container_ids` and, once resolved,
`rdc_container_state`) and reports success only from that fresh reading, never
from the target's own exit code. A zero exit code from the build, the start, the
restart or the reopen is not evidence the container is running afterward:
`rdc_start` and `rdc_restart` report success as soon as the underlying
`docker start`/`docker restart` call returns, with no re-inspection of their own
after that point, and `rdc_reopen`'s own exit code does not by itself confirm the
container is running afterward: by default it execs into the container to read
`$HOME` while seeding the VS Code server and dies if that exec cannot read it, so
on that default path a zero exit does carry some evidence the container
answered, but under `SKIP_VSCODE_SERVER_SEED=1` that exec is skipped entirely and
the container is probed not at all, so this skill's own post-action read is not
redundant with any of the three, even though `rdc_build`'s own trailing
`rdc_status` call happens to already re-read state after a successful build.
This skill performs its own fresh read uniformly after all four targets rather
than relying on that one target's internal behavior. When the fresh read
disagrees with what the chosen target should have produced (built, started or
restarted but not running afterward, or reopened but no longer running at all),
this skill reports the target that ran, the state the fresh read found, and that
the two disagree, and it never reruns the target on its own to try again.

## Failure semantics

- A precondition check fails: Stage 1's delegated `gd-instance-list` verdict is
  this skill's only precondition. A failure there stops this skill before stage 2
  ever reads the container: print the failing check's message and remedy
  unchanged, and state that no target in `## Invocation map` was attempted,
  naming all four (`## Diagnosis`, stage 1).
- An action the skill took did not verify: Report the target that ran, the state
  the post-action read found, and that the two disagree; never retried silently
  (`## Verification`). This is also this skill's answer to two task-specific
  conditions: a target that exits zero while the container is not running
  afterward is reported this way, never as success from the exit code alone; and
  `make build PROFILE=<name>` refusing because a container already exists (a race
  between stage 2's read and the target's own guard) is treated as a diagnosis
  that was already wrong the instant the guard fired; this skill re-reads
  container state (`## Diagnosis`, stage 2) and switches to
  `make start PROFILE=<name>` or `make reopen PROFILE=<name>` based on what that
  fresh read shows, never passing a force flag to get past the guard, because the
  refusal is the guard working.
- A step needs the operator (SSO, `sudo`, a key): Three moments reach this
  condition. First, any operator-facing remedy `gd-instance-list`'s own stage 1
  verdict names (an SSO login, starting the local engine, freeing disk space) is
  stated, waited on, and re-verified by re-invoking `gd-instance-list` before this
  skill's own diagnosis can proceed, never assumed to have succeeded, per Section
  4.2's interaction contract quoted in this document's introduction. Second,
  `rdc_require_container` itself needs the operator when more than one container
  carries the selected profile's labels, or when the `PROFILE=<name>` given
  matches nothing (`## Diagnosis`, stage 2 step 2): its own failure already states
  every candidate and the exact `PROFILE=<name>` invocation to retry with,
  printed unchanged, and this skill waits for the operator to supply it and
  re-invoke rather than guessing. Third, a build, an `up` or a reopen, or a
  profile folder, that the selection refuses (uncommitted `.devcontainer`, a
  profile with changes that are not pushed, an origin whose URL holds a
  password, or, for a profile that sets `tool_ref`, a ref origin does not have,
  an origin that is not https, a missing credential or a missing `timeout`) is
  stated with its remedy and waited on, and the remedy names the command that
  ran, which the operator runs again; this skill never sets an override or `DEV=1`.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  creates no AWS resource, runs no `terragrunt apply` or `terragrunt destroy`,
  and performs no phase 4 cutover. `GATE-APPLY`, `GATE-CUTOVER` and
  `GATE-DESTROY` are `gd-env-setup-remote`'s and a future teardown skill's
  concern, not this one's.
- An answer fails validation: This skill asks nothing of its own (Section 4.2's
  own roster entry: "Asks: Nothing") and never calls `answers.validate`. The one
  question this plugin ever asks under ambiguity (which remote instance, Section
  4.1.1) belongs to `gd-instance-list`'s own stage 1 invocation, not to this
  skill; this skill never re-asks it.
- The operator aborts: An abort during stage 1 or stage 2 of `## Diagnosis`
  leaves no state changed, since both stages only read: `gd-instance-list`'s own
  delegated verdict and this skill's own container reads perform no action of
  their own. An abort after this skill has started running the target
  `## Invocation map` chose may leave that target's own effect complete or
  partial, exactly as if the operator had run the target directly and interrupted
  it themselves; this skill retries nothing on its own, and its next invocation
  reads the machine's actual state fresh (`## Diagnosis`, stage 2) rather than
  assuming the interrupted run finished.

## Related specifications

- Section 4.2, `repos/spec/devcontainer-platform.md`: `gd-container-local` asks
  nothing, diagnoses, then builds, starts or reopens, and ends with a running
  container; the interaction contract this document's introduction quotes.
- Section 4.2.1: the thirteen checks `gd-instance-list` owns, delegated by
  reference in `## Diagnosis` stage 1 rather than restated.
- Section 4.2.2: the failure-semantics table this document's own
  `## Failure semantics` list instantiates for this skill's five conditions.
- Section 3.3: `rdc_backend`, `rdc_container_ids` and `rdc_require_container`,
  the primitives `## Diagnosis` stage 2 reads through rather than resolving a
  container a second way.
- Section 3.1: `rd_devcontainer_up`, the wrapper `rdc_build` uses to translate a
  devcontainer CLI failure into a diagnosed remedy, which this skill relies on
  rather than reimplementing.
- Section 2: G1 and G2's happy paths end at a named build before this skill
  exists, and at a repeatable diagnosis once it does.
- `docs/profiles.md`: how a profile selects its container, volumes and engine.
- AC-3.1 (Section 3): no primitive reinvented; `## Diagnosis` stage 2 names the
  exact `container.sh` functions it reuses rather than a new resolution scheme.
