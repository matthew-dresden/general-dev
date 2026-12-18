# gd-kit

`packages/gd-kit` is the release and repository tooling that more than one repository needs, packaged on its own: standard library only, Python 3.11 or later, no runtime dependency. This repository uses it for the release, the title check, the secret scan, the git hooks and the GitHub settings; another repository installs it by tag and uses the same code. [ADR 0001](adr/0001-shared-gd-kit.md) records why it was extracted.

## Modules

Each module has one job. The import name is `gd_kit`.

| Module | What it does |
|---|---|
| `conventional` | Which pull request titles are approved (`type(scope)!: description`, an approved type, at most 100 characters) and the release level each one makes: `!` is major, `feat` is minor, anything else is a patch. |
| `semver` | Strict `major.minor.patch` versions and their bumps, the newest release tag for a tag prefix (chosen by value, ignoring every other tag form), the next version a list of titles calls for, and `PathFilter`, which narrows the commits that count to those touching some paths. Also the name grammar `[a-z0-9][a-z0-9-]*` and a caller-supplied set of reserved names. |
| `release` | Tag, push and create the GitHub Release at the version the merged titles call for, for any prefix and release name, and heal a tag whose GitHub Release is missing. |
| `secrets_scan` | Nine generic detectors selectable by name, extra detectors a caller supplies, and the staged-index and commit-range scans. There is no ignore list. |
| `githooks` | Pre-commit and pre-push hook content, installation that refuses to overwrite a hook it did not write, and the push-range derivation the pre-push hook needs. |
| `github_settings` | A declared repository and branch ruleset, verified against the live repository and applied to it. |
| `runner` and `gitcmd` | The injected command runner every function that runs `git` or `gh` takes, and the one git subprocess wrapper the rest share. |

## How this repository consumes it

Through `PYTHONPATH` only. The repository root is neither a package nor a uv workspace, so `make test` installs nothing and stays hermetic. `devcontainer_config` imports `gd_kit`, so every command that runs one needs both source trees on the path, and each place that sets a path names both:

- the Makefile, as `PYTHON_SRC_PATH`;
- the remote-docker scripts, as `RD_PYTHONPATH` in `.devcontainer/remote-docker/lib.sh`;
- postCreate, as `DEVCONTAINER_SCRIPTS_DIR` and `GD_KIT_SRC_DIR`;
- pytest, as `pythonpath` in `pyproject.toml`, which also names both packages as coverage sources.

`tests/test_python_path_wiring.py` fails when a script or an example sets the path to the scripts directory alone. The kit's tests are in this repository's `tests/`, because `make test` runs that directory.

What only this repository knows stays in `devcontainer_config`. `plugin_release` reads the plugin name from `.claude-plugin/plugin.json`, derives the prefix `<name>--v`, and refuses a manifest that carries a `version`. `secrets` builds the two detectors that need this repository's data, every resolved hostcreds value and every line of `shell.env`, and hands them to the kit as extra detectors, so the output of `make lint-secrets` is the kit's report with those two count lines in it.

This repository has one release tag class, `devcontainer--v<semver>`. The kit has no tag of its own: its version is the tag of the commit that holds it.

## How another repository consumes it

Pin a release tag of this repository and name the package's subdirectory:

```sh
pip install "gd-kit @ git+https://github.com/matthew-dresden/general-dev@devcontainer--v<version>#subdirectory=packages/gd-kit"
```

Then use the modules the repository needs. Release a series from the commits that touch its own paths:

```python
from gd_kit.release import publish
from gd_kit.runner import subprocess_runner
from gd_kit.semver import PathFilter

publish(
    root,
    prefix="demo--v",
    release_name="Demo",
    remote="origin",
    runner=subprocess_runner,
    path_filter=PathFilter(include=("profiles/demo/",)),
)
```

The tag prefix makes each series separate: `demo--v1.2.0` and `core--v3.0.1` are found and bumped on their own, and a tag of another prefix is never read as a release of this one. An exclusion needs an inclusion beside it, so `PathFilter(include=(".",), exclude=(":(exclude)profiles/",))` releases everything except the profiles.

## Releasing and checking titles

`make release` is what `.github/workflows/release.yml` runs on every push to `main`. It tags the commit, pushes the tag and creates the GitHub Release, so it needs git, gh and `GH_TOKEN`, and it is for a merge to the default branch. `make pr-title` is what `.github/workflows/pr-title.yml` runs: it checks the title in the environment variable `PR_TITLE` and prints the release it makes. Set `PR_TITLE` in the environment, never on the command line, when a title holds a dollar sign, because make expands a variable given as an argument. [Releasing the plugin](skills.md#releasing-the-plugin) describes the release itself.

## GitHub settings

`config/github-settings.json` declares what GitHub should be set to: squash merge only, with the pull request title as the commit subject and a blank body, auto-merge on, merged branches deleted, and the `main-protection` ruleset with its rules and the four checks it requires, each bound to the GitHub Actions app.

- `make github-verify` reads the live settings with `gh api` and prints every difference, then exits 1. It changes nothing.
- `make github-apply RULESET_BACKUP=<path>` writes the declaration. It saves the live ruleset to the path first and refuses to run without one. With auto-merge on, it writes the ruleset before it enables auto-merge, so a pull request can never merge on its own before the checks that gate it are required. It writes only what differs, reads the settings back, and fails if anything still differs.

The repository comes from `GITHUB_REPOSITORY` when set, else from the checkout gh runs in. `tests/test_github_settings_config.py` fails when a job that runs on `pull_request` is missing from the required checks, so a red check could not merge, and when a required check is reported by no such job, so nothing could ever merge. Adding a job to a workflow that runs on pull requests means adding its name to the required checks in the same change. [ADR 0002](adr/0002-autonomous-merge.md) records why a pull request merges on its own once those checks pass.
