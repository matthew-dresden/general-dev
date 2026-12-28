---
name: gd-container-verify
description: >-
  Read-only container-state verification, reading the state of every container
  of the project and checking one profile's container, reporting backend,
  container, profile, image and volume state, and flags uncommitted changes,
  branches with no upstream, unpushed commits, stashes and unpushed tags in
  every repository of the workspace, on any engine; performs no repair of its
  own and names the exact remedy for every finding.
---

# gd-container-verify

This skill answers "what state is the container in, and is anything about to
be lost" without changing anything. It reads only: `make status` for the
backend and for every container of the project with the profile that built it,
its image and its volumes, and `make check PROFILE=<name>` for the work a
rebuild would strand in the profile's workspace volume: uncommitted changes,
branches with no upstream, commits no remote has, stashes and tags no remote ref
contains, in every repository under the workspace. It performs no repair: every
finding names the exact command or skill that fixes it, and the operator (or the
named skill) runs it.

The primitives beneath both targets are `container.sh`'s `rdc_status`,
`rdc_check` (whose `rdc_check_one` runs
`python3 -m devcontainer_config.cli workspace-guard` against each container),
`rdc_container_ids` and `rdc_require_container`; this skill
runs the targets rather than re-deriving container state a second way, the
same reuse rule `gd-env-doctor`'s container-state group and
`gd-container-lifecycle`'s inventory already follow.

## Invocation map

- State
  - What this skill runs: `make status`
  - Notes: Read-only on both backends and needing no `PROFILE`; the right first
    read whenever something looks wrong. It lists every container this project
    owns on the engine with the profile that built it, its image and its
    volumes. `make status ALL=1` reads every engine, one after the other.
- Fleet
  - What this skill runs: `make list-containers`
  - Notes: Read-only sweep of every engine, the local one plus every configured
    instance's, one line per container this project's label owns, per-engine
    reachability in the mix. The listing answer when several profiles or engines
    are in play and `make status`'s active-backend view is not wide enough.
    `make profile-list` adds every profile with no container yet.
- Work-loss guard
  - What this skill runs: `make check PROFILE=<name>`
  - Notes: On every engine, local and remote alike: reports uncommitted
    changes, branches with no upstream, unpushed commits, stashes and unpushed
    tags in every repository of the workspace, `repos/*`, worktrees and
    submodules included, one finding per repository path, non-zero when it finds
    any. `make check ALL=1` checks
    every container of the project on every engine and refuses `PROFILE`
    beside it.

## Checks

- a container exists for the profile on the active backend
  - Prevents: later commands failing against a container that is not there
  - Failure message: no container for profile `<name>` exists on the active
    context
  - Remedy: Name `make up PROFILE=<name>` (builds, starts and opens) or
    `make build PROFILE=<name>` (builds and stops there); this skill runs
    neither. When the container may be on another engine, name
    `make list-containers`.
- the workspace volume holds no uncommitted or unpushed work
  - Prevents: a rebuild cloning again and stranding container-only work
  - Failure message: `make check PROFILE=<name>` names each repository path and
    what it holds that exists nowhere else
  - Remedy: State the check's own remedy verbatim: push from inside the
    container, or destroy deliberately with
    `make clean PROFILE=<name> ALLOW_UNPUSHED=1`
    via `gd-container-lifecycle`; this skill never pushes and never sets an
    override.
    With no terminal for the shell that remedy opens, `make exec PROFILE=<name>
    CMD='<command>'` runs one command there (`docs/devcontainer.md`, A shell or
    one command in the container).

## Failure semantics

- A target exits non-zero: Report the target's own output and remedy verbatim;
  never interpret a non-zero exit as a clean state.
- An action the skill took did not verify: Not applicable by construction: this
  skill runs nothing that changes state, so there is nothing to verify beyond
  the reads themselves.
- A gate is reached (Section 4.4): This skill reaches no Section 4.4 gate: it
  writes nothing and calls nothing against AWS.
- The operator aborts: Nothing to unwind: the machine is exactly as it was.

## Related skills

- `gd-container-local` and `gd-container-remote`: act on the state this
  skill reports.
- `gd-container-lifecycle`: the destructive path a dirty-volume finding
  points at, behind its own confirmation.
- `gd-env-doctor`: the fuller findings list this skill's two reads fold
  into.
