# 0001: Share the release and repository tooling as gd-kit

## Status

Accepted.

## Context

The title rules, the semver calculation, the tagging, the secret scanner and the
git hooks lived inside `devcontainer_config`, the Python package of this
repository's plugin scripts. A second repository that wanted the same release
behavior could only copy them, and a copy drifts: two sets of title rules, two
version calculations and two secret scanners would each be changed on their own
and stop agreeing. The code also mixed two kinds of thing, what any repository
needs (approve a title, find the newest tag for a prefix, scan a staged diff)
and what only this one knows (the plugin name in a manifest, the hostcreds
values, the lines of `shell.env`).

## Decision

The first kind moves to `packages/gd-kit`, a package on its own that uses only
the standard library, and the second stays in `devcontainer_config` and passes
what it knows to the kit.

- The kit holds `conventional`, `semver`, `release`, `secrets_scan`, `githooks`,
  `github_settings`, `profile`, and the six helpers they share, `runner`,
  `gitcmd`, `nesting`, `pathlook`, `executables` and `launch`.
  [gd-kit.md](../gd-kit.md) describes each.
- This repository reaches the kit through `PYTHONPATH`, never by installing it.
  The root stays unbuilt (`[tool.uv] package = false`, no build system, no
  workspace), so `make test` installs nothing from this repository, and the lint
  policy tests download the linters on their first run. Every place that sets a
  Python path names both source trees, `packages/gd-kit/src` beside the scripts
  directory, and a test fails when one names only the scripts directory.
- Another repository installs the kit with pip, pinning a release tag of this
  repository and naming the subdirectory `packages/gd-kit`. The package has a
  build backend and a README for that purpose.
- This repository keeps exactly one release tag class,
  `devcontainer--v<semver>`. The kit has no tag of its own, so its version is
  the tag of the commit that holds it. The `version` in its `pyproject.toml` is
  a placeholder for the same reason the plugin manifest carries none: a second
  number goes stale. A ruleset forbids updating or deleting a tag of that class,
  so a release tag cannot be moved; [GitHub settings](../gd-kit.md#github-settings)
  lists it.
- A release is parameterized by a tag prefix and a release name, and narrowed by
  an optional path filter, so one repository can release several series. The
  plugin-specific part stays here: the prefix is `<name>--v` with the name read
  from the manifest, and a manifest that carries a `version` is refused.
- The secret scanner takes detectors by name and accepts extra ones. This
  repository hands it its hostcreds and `shell.env` detectors, and
  `make lint-secrets` prints what it printed before.
- The hooks are repository-agnostic: each execs a make target, so a repository
  needs only `hooks-run` and `hooks-run-push`. The kit recognizes only its own
  marker line, as a whole line, so another tool's hook is never overwritten. A
  repository whose hooks an earlier writer left behind passes that writer's
  marker line to `install` with `--earlier-marker`, and a hook carrying it is
  upgraded on the next install instead of being refused as someone else's hook
  (see [the commands](../gd-kit.md#commands)). The kit names no consumer.

## Consequences

- A change to the title rules, the version calculation, the scanner or the hooks
  is made once and reaches every repository that pins a tag containing it.
- `devcontainer_config` imports `gd_kit`, so a command that runs it without the
  kit on the path fails at import time. The Makefile, the remote-docker scripts,
  postCreate and the documented examples all name both trees, and
  `tests/test_python_path_wiring.py` holds them to it.
- The moved code is deleted from `devcontainer_config`, not left beside the kit,
  and `tests/test_superseded_code_removed.py` fails if a moved module or
  function comes back or if any file names one by its old address.
- The kit's tests stay in this repository's `tests/`, because `make test` runs
  that directory and the kit has no suite of its own to run elsewhere.
- Release behavior is unchanged: the same titles make the same tags at the same
  versions. The release name grammar is `[a-z0-9]+(-[a-z0-9]+)*`, the rule the
  plugin-name check always applied, so no name that was valid is refused and
  none that was refused is admitted. A tag prefix may not end in a digit or a
  dot, so two series cannot claim one tag. The plugin name is `devcontainer`, so
  no tag changes.
