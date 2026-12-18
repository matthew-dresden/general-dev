# 0002: Pull requests merge on their own once the required checks pass

## Status

Accepted, by the owner's explicit decision.

## Context

A pull request into `main` used to wait for a person to press merge. The `main-protection` ruleset already requires a pull request, allows only squash, and requires the `pr-title` check; it required no other check, so the person who pressed merge was also the only thing standing between a red `lint` or `test` job and `main`. `CLAUDE.md` lists the workflows, the dependency manifests, `shell.env` and the devcontainer definition as critical files that require manual review before a change.

## Decision

A pull request merges automatically once every required check passes. The owner made this decision explicitly, and it overrides the manual review of critical files that `CLAUDE.md` describes: a change to a critical file merges when the checks pass, with no review step before it.

- Auto-merge is enabled on the repository, and `squash_merge_commit_title` is the pull request title with a blank body, so the title the `pr-title` check approved is the commit subject and decides the release.
- The `main-protection` ruleset requires four checks, `lint`, `test`, `ssh-engine-integration` and `pr-title`, each bound to the GitHub Actions app so a status of the same name from another app cannot satisfy it, and it has no bypass actors.
- Merged branches are deleted.
- All of it is declared in `config/github-settings.json`. `make github-verify` reports any difference from the live repository, and `make github-apply` writes the declaration, the ruleset before auto-merge is enabled.

## Consequences

- The required checks are the only gate, so each must be able to fail. A weakened workflow, a removed job or a check that always passes is a way to merge without a review, and the review that would have caught it is the review this decision removes.
- `tests/test_github_settings_config.py` ties the checks to the workflows: it fails when a job that runs on `pull_request` is not a required check, and when a required check is reported by no such job. A new job on pull requests is therefore required in the same change that adds it.
- `CLAUDE.md` is not edited by this decision. Its critical-file list still names what warrants care, and this record is what takes precedence over its manual review for as long as auto-merge is on. Turning auto-merge off, or changing the required checks, is a change to `config/github-settings.json` and a run of `make github-apply`.
- Applying the settings to the live repository is a deliberate step and not part of a merge: `make github-apply` needs a path for the backup of the live ruleset and changes the real repository.
