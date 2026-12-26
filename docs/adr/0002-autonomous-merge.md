# 0002: Pull requests merge on their own once the required checks pass

## Status

Accepted, by the owner's explicit decision.

## Context

A pull request into `main` used to wait for a person to press merge. The
`main-protection` ruleset already requires a pull request, allows only squash,
and requires the title check; it required no check of the code, so the person
who pressed merge was also the only thing standing between a failing build and
`main`. `CLAUDE.md` lists the workflows, the dependency manifests, `shell.env`
and the devcontainer definition as critical files that require manual review
before a change.

## Decision

A pull request merges automatically once every required check passes. The owner
made this decision explicitly, and it overrides the manual review of critical
files that `CLAUDE.md` describes: a change to a critical file merges when the
checks pass, with no review step before it.

- Auto-merge is enabled, the squash commit subject is the pull request title so
  the title the `pr-title` check approved decides the release, and the
  `main-protection` ruleset requires the checks that gate the merge, each bound
  to the GitHub Actions app so a status of the same name from another app cannot
  satisfy it. The settings and the checks are listed once, in [the settings
  section of gd-kit.md](../gd-kit.md#github-settings), and declared in
  `config/github-settings.json`. `make github-verify` reports any difference
  from the live repository, and `make github-apply` writes the declaration, the
  rulesets before auto-merge is enabled.
- The decision also covers the principle in `CLAUDE.md` that results are
  "reviewed and approved by a human developer": for a merge, the passing
  required checks are that approval. A person still reviews what they choose to
  review, but no merge waits for one.
- The guidance in `gd-quality` to flag a change to a workflow file for human
  review is advisory from now on. The change is listed in the pull request body
  for the owner, and the listing does not hold the merge.

## Consequences

- The required checks are the only gate, so each must be able to fail. A
  weakened workflow, a removed job or a check that always passes is a way to
  merge without a review, and the review that would have caught it is the review
  this decision removes.
- `tests/test_github_settings_config.py` ties the checks to the workflows: it
  fails when a job that runs on `pull_request` is neither a required check nor
  needed, directly or through other jobs, by one, and when a required check is
  reported by no such job. A new job on pull requests is therefore required, or
  waited for by a required job, in the same change that adds it.
- `CLAUDE.md` is not edited by this decision. Its critical-file list still names
  what warrants care, and this record is what takes precedence over its manual
  review for as long as auto-merge is on. Turning auto-merge off, or changing
  the required checks, is a change to `config/github-settings.json` and a run of
  `make github-apply`.
- Applying the settings to the live repository is a deliberate step and not part
  of a merge: `make github-apply` needs a path for the backup of the live
  repository settings and rulesets and changes the real repository.
