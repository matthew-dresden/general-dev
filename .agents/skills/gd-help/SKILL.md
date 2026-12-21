---
name: gd-help
description: >-
  The roster index, mapping the skill hierarchy and its eight families, names
  the one skill to invoke for a stated goal, and points at the make targets each
  family drives; reads only, changes nothing, and is itself the entry point
  every other skill names when the right skill is unclear.
---

# gd-help

This skill is the roster's front door: given a goal in the operator's words, it
names the one skill to invoke and the make targets that skill drives. It
performs nothing itself; every item below is a pointer, and the canonical roster
it indexes is the list in `docs/skills.md`, which `tests/test_skill_lint.py`
pins to the directories actually present, so this index cannot name a skill that
does not exist.

The hierarchy is one flat namespace, `gd-<name>`, grouped into eight
families by the middle segment. The list below is this skill's
invocation map: each family's make targets, beside its members.

## Invocation map

- env-
  - Members: `gd-env-setup-local`, `gd-env-setup-remote`, `gd-env-setup-azure`,
    `gd-env-setup-gcp`, `gd-env-doctor`
  - Drives: `make init`, `make local` (and its `make disconnect`),
    `make remote`, `make connect-start`; the Section 4.2.1 check contract
- project-
  - Members: `gd-project-onboard`
  - Drives: `make init`, `make keybindings`
- instance-
  - Members: `gd-instance-create`, `gd-instance-fleet`, `gd-instance-list`,
    `gd-instance-destroy`, `gd-engine-ssh`
  - Drives: `make instance-init` (all three provisioned kinds: the EC2 default,
    `CLOUD=azure LOCATION=<location>`, or
    `CLOUD=gcp PROJECT=<project-id> ZONE=<zone>`), `make instance-plan`,
    `make instance-deploy`, `make instance-link`, `make list-instances`,
    `make instance-status`, `make instance-stop`, `make instance-start`,
    `make instance-destroy`; the ssh engine kind's lifecycle:
    `make engine-init`, `make engine-verify`, `make engine-remove`
- container-
  - Members: `gd-container-local`, `gd-container-remote`, `gd-container-verify`,
    `gd-container-lifecycle`
  - Drives: `make build PROFILE=<name>`, `make start PROFILE=<name>`,
    `make restart PROFILE=<name>`, `make reopen PROFILE=<name>`,
    `make status`, `make check PROFILE=<name>`, `make clean PROFILE=<name>`,
    `make rebuild PROFILE=<name>`, `make list-containers`; `PROFILE=<name>`
    selects the container, `ALL=1` takes the fleet forms of `start`, `stop`,
    `restart`, `check` and `clean`, and `make status` and
    `make list-containers` list every profile; a build of a profile that sets
    `tool_ref` clones origin at that ref, takes `DEV=1` to let the ref be a
    branch or a commit, and needs the coreutils `timeout` (`gtimeout` on macOS)
- creds-
  - Members: `gd-creds-setup`, `gd-creds-rotate`, `gd-creds-doctor`
  - Drives: `make creds-init PROFILE=<name>`, `make push-creds PROFILE=<name>`,
    `make verify-container PROFILE=<name>`
- profile-
  - Members: `gd-profile-create`, `gd-profile-apply`, `gd-profile-doctor`
  - Drives: `make profile-list`, `make profile-init PROFILE=<new>
    FROM=<existing>`, `make profile-check PROFILE_FILE=<path>`,
    `make profile-validate PROFILE=<name>`, `make profile-diff PROFILE=<name>`,
    `make push-creds PROFILE=<name>`; `PROFILE=<name>` selects the profile
- cert-
  - Members: `gd-cert-lifecycle`
  - Drives: `make cert-ca`, `make cert-client`, `make cert-publish`,
    `make cert-install`, `make cert-status`
- skills-
  - Members: `gd-skills-install`, `gd-skills-remove`, `gd-skills-scope`
  - Drives: `make skills-install`, `make skills-remove`, `make skills-list`
    (AGENT= and SCOPE= selectors)
- (cross-cutting)
  - Members: `gd-quality`, `gd-help`
  - Drives: `make validate`, `make lint`, `make test`

## Resolution rules

1. Goal mentions a fresh clone or first run: `gd-project-onboard`, which ends at
   the env- setup for the engine and then at `gd-profile-create`.
2. Goal is about where builds run (this machine, an instance, fleet state,
   or removing an instance): the instance- family, in that order.
3. Goal is about a container's build, run, state or destruction: the
   container- family, which names the profile on every target; verification
   before action. A container is built from a profile, so a goal with no
   profile yet starts at `gd-profile-create`.
4. Goal mentions credentials, the keychain or the secrets: the creds-
   family; `gd-creds-doctor` when the question is "is it working".
5. Goal mentions certificates or expiry: `gd-cert-lifecycle`.
6. Goal is a red `make validate`: `gd-quality`.
7. Goal is about a profile: the profile- family. A new profile is
   `gd-profile-create`, putting a profile into a container is
   `gd-profile-apply`, and "why does this profile not work" is
   `gd-profile-doctor`.
8. Anything else, or an ambiguous goal: state the two closest items above and
   ask, never guess into a destructive skill.

## Failure semantics

- The goal matches no item: Say so plainly, name the closest families, and stop;
  never invent a skill or route a goal to `gd-instance-destroy` or
  `gd-container-lifecycle` by elimination.
- The named skill does not resolve: Report the gap (the roster in
  `docs/skills.md` and the directories cannot disagree silently); stop rather
  than substituting a different skill.
- The operator aborts: Nothing to unwind: this skill is a read.

## Related specifications

- `docs/skills.md`: the canonical roster this index summarizes.
- `make help`: the target-level view of the same surface; every entry on
  this document's Drives lines is verified against it.
