---
name: gd-container-verify
description: >-
  Read-only container-state verification, running make status and make check,
  reporting backend, container, image and volume state, and flags uncommitted
  changes, branches with no upstream and unpushed commits in every repository of
  the workspace, on any engine; performs no repair of its own and names the
  exact remedy for every finding.
---

# gd-container-verify

This skill answers "what state is the container in, and is anything about to
be lost" without changing anything. It reads only: `make status` for the
backend, container, image and volumes, and `make check` for the work a
rebuild would strand in the workspace volume: uncommitted changes, branches
with no upstream and commits no remote has, in every repository under the
workspace. It performs no repair: every finding names the exact command or
skill that fixes it, and the operator (or the named skill) runs it.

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
  - Notes: Read-only on both backends; the right first read whenever something
    looks wrong.
- Fleet
  - What this skill runs: `make list-containers`
  - Notes: Read-only sweep of every engine, the local one plus every configured
    instance's, one line per container this project's label owns, per-engine
    reachability in the mix. The listing answer when several clones or engines
    are in play and `make status`'s active-backend view is not wide enough.
- Work-loss guard
  - What this skill runs: `make check`
  - Notes: On every engine, local and remote alike: reports uncommitted
    changes, branches with no upstream and unpushed commits in every repository
    of the workspace, `repos/*`, worktrees and submodules included, one finding
    per repository path, non-zero when it finds any.

## Checks

- a container exists for the active backend
  - Prevents: later commands failing against a container that is not there
  - Failure message: no container for the project exists on the active context
  - Remedy: Name `make up` (builds, starts and opens) or `make build` (builds
    and stops there); this skill runs neither.
- the workspace volume holds no uncommitted or unpushed work
  - Prevents: a rebuild cloning again and stranding container-only work
  - Failure message: `make check` names each repository path and what it holds
    that exists nowhere else
  - Remedy: State `make check`'s own remedy verbatim: push from inside the
    container, or destroy deliberately with `make clean FORCE=1` via
    `gd-container-lifecycle`; this skill never pushes and never sets `FORCE`.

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
