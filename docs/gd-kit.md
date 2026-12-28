# gd-kit

`packages/gd-kit` is the release and repository tooling that more than one
repository needs, packaged on its own: standard library only, Python 3.11 or
later, no runtime dependency. This repository uses it for the release, the title
check, the secret scan, the git hooks, the GitHub settings and the container
profiles; another repository installs it by tag and uses the same code. The
modules are listed below, and the [Commands](#commands) section covers the hook
and scan commands a repository calls without glue. [ADR
0001](adr/0001-shared-gd-kit.md) records why it was extracted.

## Modules

Each module has one job. The import name is `gd_kit`.

- `conventional`: Which pull request titles are approved
  (`type(scope)!: description`, an approved type, at most 100 characters) and
  the release level each one makes: `!` is major, `feat` is minor, anything else
  is a patch. A scope admits `.`, `_` and `/`, so it is not a name, and a caller
  that uses one as a name validates it itself.
- `semver`: Strict `major.minor.patch` versions and their bumps, the newest
  release tag for a tag prefix (chosen by value, ignoring every other tag form),
  the next version a list of titles calls for, and `PathFilter`, which narrows
  the commits that count to those touching some paths: an include is a plain
  path, and an exclude is exactly `:(exclude)<path>`. Also the name grammar
  `[a-z0-9]+(-[a-z0-9]+)*` and a caller-supplied set of reserved names.
- `release`: Tag, push and create the GitHub Release at the version the merged
  titles call for, for any prefix and release name, and heal a tag whose GitHub
  Release is missing.
- `secrets_scan`: Eleven generic detectors selectable by name, extra detectors a
  caller supplies, and the staged-index and commit-range scans. A range scan
  reads each commit's message as well as its added lines, says when it covers
  the whole history, and closes a finding with the way out the caller names.
  There is no ignore list.
- `githooks`: Pre-commit and pre-push hook content, installation that refuses to
  overwrite a hook it did not write, and the push-range derivation the pre-push
  hook needs. The make target that installs the hooks is the caller's, and so
  are the marker lines of an earlier writer's hooks: the kit names no consumer.
- `github_settings`: A declared repository and its branch and tag rulesets,
  verified against the live repository and applied to it.
- `nesting`: The one limit on how deeply parsed JSON may nest, 32 levels, and
  the check that enforces it without recursion. The profile validator, the
  Claude settings renderer and the GitHub settings call it before they walk a
  document they did not build, so a document nested past the limit is refused
  with one message on every Python, however deep the interpreter's JSON parser
  reads. `parse_json` is the parse for a caller that has the text of a JSON
  file and a name to call it by: it is `json.loads` with that check behind it,
  and a text nested past the limit is refused with `TooDeepError`, whether the
  parser read it or gave up on it first. The message is `<name> is nested too
  deeply, more than 32 levels` and holds no part of the document. A text that
  is not JSON is still the parser's `json.JSONDecodeError`, which the caller
  words for itself. Every reader of a JSON file in `devcontainer_config` calls
  it, and so does the reader of what `devcontainer read-configuration` prints,
  which echoes `devcontainer.json`. Each keeps its own error type and its own
  words around the message.
- `pathlook`: The look-ups of a path that report what the disk refuses:
  `mode_of`, `is_file`, `is_dir` and `exists`. Each answers "no" only when
  nothing is there, and raises the `OSError` for any other refusal (a folder
  with no search permission, a name that is too long, a loop of links). They
  read the path with `Path.stat`, so a refusal is raised on every Python, where
  `Path.is_file`, `Path.is_dir` and `Path.exists` raise it before 3.14 and answer
  "no" for it from 3.14, which reads a path the disk refused as one that is not
  there. A caller that reports a path it cannot read calls these and words the
  refusal in its own error type, with the path and the reason, and takes the
  first step of the remedy from `remedy_for`, which asks for a search permission
  only when the reason is a permission and not for a name that is too long or a
  loop of links; a probe for an optional file that treats "cannot tell" as "not
  there" keeps the `Path` methods.
- `executables`: `resolve_executable` looks a tool up on `PATH` with
  `shutil.which` and returns its absolute path, which is what the caller starts,
  so the program that runs is the one that was found and no process is started by
  a bare name. Only the absolute entries of `PATH` are searched: the empty entry,
  `.` and any other relative entry mean a directory of the working directory,
  where a checkout could carry a program of its own, so they are skipped and a
  tool that only one of them holds is not found. An unset `PATH` is the platform
  default, as it is for a bare name. The path is returned as found, so a `..`
  after a symlinked directory in an entry means what the kernel makes of it. A
  tool that is not on `PATH` is `ExecutableNotFoundError`, whose message names
  the tool, and the caller words the failure for the command that could not run.
  The look-up reads `PATH` at every call and keeps nothing, so a tool installed
  after the process started is found. `launch` starts a bare name by the path it
  finds. The look-up has no copy: every tracked file that looks a tool up uses
  this one, and the four files that run outside the kit import it through the
  bootstrap the `launch` entry describes, which `tests/test_kit_bootstrap.py`
  holds to.
- `launch`: The one place the kit starts a process. `launch` returns the
  finished process with its output decoded as UTF-8, and text that is not UTF-8
  is `UnicodeDecodeError`, never replaced. `launch_bytes` returns the bytes, for
  output that is a path, and takes the same `cwd`, `env` and `timeout`.
  `launch_background` starts a process and returns it running, a `Popen[bytes]`,
  without waiting for it, for a caller that holds a child for as long as it
  works: a forward it reads from a pipe, a daemon whose output goes to a log. It
  takes `stdin`, `stdout`, `stderr`, `env` and `start_new_session` and no other
  option, and refuses and resolves a command as `launch` does; the child is the
  caller's to read from and to end. A command is a sequence of `str`: a word of
  another type is `LaunchError`, which names its position and its type and
  never its value, before anything starts. A bare program name is looked up
  once, at the call, by `resolve_executable`, and the path found is what
  starts, so a name that is not on `PATH` is `ExecutableNotFoundError` and a
  relative entry of `PATH` is never searched. An absolute path is started as
  given, and a relative path that holds a separator (`./tool`, `bin/tool`) is
  `LaunchError`. There is
  no shell and no option for one, so an argument reaches the program as the text
  it is. A command that exits non-zero is returned and not raised. The launcher
  has no deadline of its own: where a caller gives `timeout`, the child is ended
  and `TimeoutExpired` is raised. `CompletedProcess`, `Popen` and
  `TimeoutExpired` are the standard library's, and so are `PIPE`, `DEVNULL` and
  `STDOUT`, which say where a stream of `launch_background` goes. The module
  hands all of them on so that a caller does not import `subprocess`, and
  `PROGRAM_NOT_FOUND` is the two errors a runner raises for a program that is
  not there (`ExecutableNotFoundError` for a name, and `FileNotFoundError` for
  an absolute path that is gone), which a caller that words the failure for its
  own command catches. `PATH` is read at every call and nothing is kept.
  `runner` and `gitcmd`, and the `repo`, `hostcreds`, `containers`, `certs`,
  `instance_ops`, `transport`, `transport_gcp`, `forwards` and `workspace_guard`
  modules of `devcontainer_config`, start their processes through it; `transport`
  and `transport_gcp` start a forward and `forwards` its daemon with
  `launch_background`. Three files that run outside the kit and the package
  start through it too: the hook `.claude/hooks/deny_bypass.py`, the postAttach
  script `.devcontainer/resmon-disks.py`, and the relay listener the Azure
  module ships to a VM that has the standard library alone. Those three and
  `workspace_guard` import the kit through the same bootstrap, which walks up
  from the file's own location (its `realpath`, so a symlink to the file
  resolves into the tree the file lives in) to the directory that holds
  `packages/gd-kit/src`, puts that directory on the path, and ends the run
  naming the path it looked for when no directory above the file holds the kit.
  The provisioning delivers the kit beside the listener, and the command that
  ships the guard to a container plants this checkout's kit beside the copy it
  runs. `tests/test_kit_bootstrap.py` runs each of the four as a program beside
  the kit and without it.
  `tests/test_one_launcher.py` holds the list of the modules
  that import `subprocess`, which can only shrink, and fails when a module that
  is not on it imports `subprocess`, or when one on it does not. It also fails
  when a tracked Python file outside the tests names another way of starting a
  process: `os.system`, `os.popen`, `os.exec*`, `os.fexecve`, `os.spawn*`,
  `os.posix_spawn*`, `os.fork*`, `asyncio.create_subprocess_*` (also through
  `asyncio.subprocess`), an event loop's `subprocess_exec` and
  `subprocess_shell`, `pty.spawn`, `pty.fork`, an import of `multiprocessing`,
  `ctypes`, `posix` or `_posixsubprocess`, an import of `subprocess` by a name
  given as text, or the `subprocess` module reached by way of another module
  (`launch.subprocess`). It also finds the `Popen` that `launch` hands on used
  for more than a type: a call, a subclass, a copy of it or a method of it, by
  any import of `launch`; an annotation and a type alias are left alone. The
  scan reads names and cannot see what a program computes: `getattr` on a
  module, `globals()`, `vars(os)`, `sys.modules` and computed `importlib`
  names, so `sys.modules["subprocess"].Popen`, and the same read through
  `globals()`, pass every guard in `launch`. A `Popen` taken from `launch` by a
  computed name, as `getattr(launch, "Popen")`, is out of sight in the same
  way. Bandit flags `eval` and `exec` of a string.
  `tests/test_gd_kit_package.py` fails when `launch` calls anything in
  `subprocess` but `run` and `Popen`, or reads anything from the module by name
  but `run`, `Popen`, `CompletedProcess`, `TimeoutExpired`, `PIPE`, `DEVNULL`
  and `STDOUT`. A name `launch` binds to one of them counts the same when it is
  used for more than an annotation.
- `profile`: Container profiles: a `profile.json` read into a typed, frozen
  profile and validated completely, the pure renderers from a profile to the
  text of the files a container is built with, and the comparison of a profile
  with a container by name. The schema and each rendered file are in
  [profiles.md](profiles.md).
- `bundles`: The vocabulary of the bundles a profile adds to the core of a
  container, `gd_kit.profile.bundles`, which the validator, the override that
  builds a container and the checks that read one back all import, so no other
  module spells a name. `CORE` is the features every container has, and
  `BUNDLES` the eight bundles in their canonical order: `aws`, `azure`, `gcp`,
  `google-workspace`, `k8s`, `node`, `python` and `terraform`.
  `DEFAULT_BUNDLES` is what a profile that leaves `bundles` out gets, and
  [`bundles`](profiles.md#bundles) says which they are. `BUNDLE_COMMANDS` is
  the commands each bundle puts on the path, which the check of a built
  container looks for. `DOCKERFILE_STEPS` is the bundles whose tools a step of
  the Dockerfile installs and not a feature, each with the command that step
  puts on the path. `BUNDLES_ENV` and `TOOL_REF_ENV` are the names of the two
  environment variables a build records its selection in, `DEVCONTAINER_BUNDLES`
  and `DEVCONTAINER_TOOL_REF`. What each bundle holds is in
  [profiles.md](profiles.md#bundles).
- `shards`: Which slice of a test suite a run keeps, so one suite can run as
  several slices at once. `read_shard` reads `TEST_SHARD_INDEX` and
  `TEST_SHARD_COUNT` from an environment and answers no slice when neither is
  set. When both are set to whole numbers of at least 1, with the index no
  larger than the count, it answers a `Shard`, and `Shard.holds` says whether a
  test id belongs to it. Anything else, such as one variable without the other,
  is a `ShardError` whose message names the variable. `slice_of` assigns a test
  id to a slice from a SHA-256 of the id, so the assignment is the same in every
  process, moves no test when others are added or removed, and puts each test in
  exactly one slice. `tests/conftest.py` is the caller.
- `coverage_shards`: The check and the join of the coverage data the slices of a
  suite wrote, one file each, named from a template with the index and the
  count in it. `check_data_files` finds the files at any depth below a folder,
  because a downloaded artifact sits in a folder of its own, and fails unless
  there is exactly one readable file for each slice. Its message names every
  file that is missing, unexpected, repeated or unreadable. The readability
  check is the module's own because `coverage combine` only warns about a file
  it cannot read and exits 0. `combine` runs the check, combines the files,
  prints the report and applies the floor its caller gives. The module needs
  coverage installed and reads the count from `TEST_SHARD_COUNT`. `make
  coverage-combine` runs it with the floor and the file template the Makefile
  declares, so the name a slice writes and the name the combine expects come
  from one line.
- `runner` and `gitcmd`: The injected command runner every function that runs
  `git` or `gh` takes, and the one git subprocess wrapper the rest share. Both
  start their process through `launch`, whose entry above says how a command is
  started and what it refuses.

## Commands

The `githooks` and `secrets_scan` modules run as commands, so a repository that
has no detector of its own calls the kit and writes no glue. Each takes `--root`,
a directory inside the repository, and uses the repository the working directory
is in without it. An exit of 0 is clean, 1 is a finding or a drifted hook, and 2
is a command that could not run, with `ERROR:` and a remedy on standard error.

`make` turns the failure of any recipe into its own exit status of 2 and prints
the module's code in its `Error N` line, so a make target that runs a module
command does not pass its code on: the split is the module command's, and a make
target tells success from failure only. This is the one place the rule is
stated, and every page that gives a module command an exit code links here.

- `python3 -m gd_kit.githooks install --install-target <target>`: Writes the
  pre-commit and pre-push hooks, and refuses a hook the kit did not write.
  `--earlier-marker <line>`, given once for each line, names a marker line that
  an earlier writer put in its hooks, so a hook that carries exactly that line
  is upgraded and not refused. The kit knows no earlier marker of its own, and a
  line that is empty, only whitespace or more than one line is refused before
  anything is written.
- `python3 -m gd_kit.githooks check --install-target <target>`: Prints
  `<hook>: match` or `<hook>: drift` for each hook, and writes nothing.
- `python3 -m gd_kit.githooks pre-push`: Reads git's pre-push standard input,
  derives the range of each ref and scans it with every generic detector.
- `python3 -m gd_kit.secrets_scan staged`: Scans the content staged for the next
  commit.
- `python3 -m gd_kit.secrets_scan range <a>..<b>`: Scans each commit in the
  range, its added lines and its message. An endpoint that starts with `-` is
  refused, because git would read it as an option and scan nothing.

The install command names no make target of its own. The hooks record the target
that installed them in a comment, which is the repository's, so it is passed as
`--install-target` and must be a plain target name. The hooks themselves run
`make hooks-run` and `make hooks-run-push`, which the repository defines.

`install` writes the hooks under `.git/hooks` and `check` reads them there, but
git runs the hooks of `core.hooksPath` instead when that setting is set: in the
repository's configuration, in the user's or the system's, or through
`GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_<n>` and `GIT_CONFIG_VALUE_<n>` in the
environment of the process. Both commands ask git which directory it runs, with
`git rev-parse --git-path hooks`, and when that is not `.git/hooks` they print
one note after their usual output. It names the directory, says where the
setting comes from when it is set, says that the hooks installed in any other
directory run only if the hooks of that directory run them, and gives the ways
out: point `core.hooksPath` at `.git/hooks`, unset it, or make the hooks of that
directory run the installed ones. Whether a directory runs them cannot be told
from its files, so the note states what git does and passes no verdict.

In a linked worktree or a submodule `.git` is a file, so there is no
`.git/hooks` for `install` to write to, and git runs the hooks of the repository
that holds the worktree, with `core.hooksPath` unset unless a configuration it
shares sets it. The note then names that directory alone and offers only the
ways out that apply: unsetting the setting when it is set, and making the hooks
of that directory run the installed ones.

The note changes no exit status: `install` writes the hooks and exits 0 where
`.git` is a directory, and `check` still exits by match or drift. A git that
cannot answer is an error that names what git said, and `install` then writes
nothing.

A scan of a range whose base is the empty tree, which is what a first push with
no remote-tracking ref scans, is headed as the full history and hints at
`git rebase -i --root`, since there is no commit to rebase onto. The report ends
by naming a way out only when the caller passes one to `render_range_report` as
`remedy`: the kit names none of its own, because which one is right belongs to
the repository that runs the scan.

## How this repository consumes it

Through `PYTHONPATH` only. The repository root is neither a package nor a uv
workspace, so `make test` installs nothing from this repository, and the lint
policy tests download the linters on their first run. `devcontainer_config`
imports `gd_kit`, so every command that runs one needs both source trees on
the path, and each place that sets a path names both:

- the Makefile, as `PYTHON_SRC_PATH`;
- the remote-docker scripts, as `RD_PYTHONPATH` in
  `.devcontainer/remote-docker/lib.sh`;
- postCreate, as `DEVCONTAINER_SCRIPTS_DIR` and `GD_KIT_SRC_DIR`;
- pytest, as `pythonpath` in `pyproject.toml`, which also names both packages as
  coverage sources.

`tests/test_python_path_wiring.py` fails when a script or an example sets the
path to the scripts directory alone. The kit's tests are in this repository's
`tests/`, because `make test` runs that directory.

`make hooks-install` and `make hooks-check` run the kit's install and check
commands, and both read the install target from the one Makefile variable
`HOOKS_INSTALL_TARGET`, so the hooks name the target that wrote them and the
check compares against that name. `make hooks-install` also passes, as
`--earlier-marker`, the one marker line an earlier hook writer of this
repository put in hooks that may still be on disk, so such a hook is upgraded;
the kit names that consumer nowhere. What only this repository knows stays in
`devcontainer_config`. `plugin_release` reads the plugin name from
`.claude-plugin/plugin.json`, derives the prefix `<name>--v`, and refuses a
manifest that carries a `version`. `secrets` builds the two detectors that need
this repository's data, the hostcreds values and every line of `shell.env`, and
hands them to the kit as extra detectors. The hostcreds values are the keychain
secrets of every profile under `GD_PROFILES_DIR`, an item that is not stored yet
skipped and named ([the scanner
section](environment-files.md#the-secrets-scanner) has the rest). The output of
`make lint-secrets` is the kit's report with those two count lines in it, and
the closing remedy of a range finding is this repository's: rotate the exposed
value first, then follow [the procedure in the environment files
page](environment-files.md#the-secrets-scanner).

`make lint-secrets` and `make hooks-run-push` run `devcontainer_config` commands
and not the kit's, because they add this repository's hostcreds and `shell.env`
detectors and print their count lines, which only this repository can supply.

This repository has one release tag class, `devcontainer--v<semver>`. The kit
has no tag of its own: its version is the tag of the commit that holds it.

## How another repository consumes it

Pin a release tag of this repository and name the package's subdirectory:

```sh
pip install "gd-kit @ git+https://github.com/matthew-dresden/general-dev@devcontainer--v<version>#subdirectory=packages/gd-kit"
```

Then use the modules the repository needs. Release a series from the commits
that touch its own paths:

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

The tag prefix makes each series separate: `demo--v1.2.0` and `core--v3.0.1` are
found and bumped on their own, and a tag of another prefix is never read as a
release of this one. A prefix does not end in a digit or a dot, because a
version begins with a digit and two series could then claim the same tag. An
exclusion needs an inclusion beside it, so
`PathFilter(include=(".",), exclude=(":(exclude)profiles/",))` releases
everything except the profiles.

## Releasing and checking titles

`make release` is what `.github/workflows/release.yml` runs on every push to
`main`. It tags the commit, pushes the tag and creates the GitHub Release, so it
needs git, gh and `GH_TOKEN`, and it is for a merge to the default branch.
`make pr-title` is what `.github/workflows/pr-title.yml` runs: it checks the
title in the environment variable `PR_TITLE` and prints the release it makes.
Set `PR_TITLE` in the environment, never on the command line, when a title holds
a dollar sign, because make expands a variable given as an argument. [Releasing
the plugin](skills.md#releasing-the-plugin) describes the release itself.

## GitHub settings

`config/github-settings.json` declares what GitHub is set to, and this section
is the one place those settings are listed in prose. Another document links here
instead of listing them again.

The file holds the repository settings and a list of rulesets. A ruleset has a
name, unique in the list, and a target that is `branch` or `tag`. Exactly one
ruleset targets a branch, and it is the only one auto-merge reads; any number
may target tags. Every ruleset also declares its `enforcement` (`active`,
`evaluate` or `disabled`), `conditions.ref_name.include` as a non-empty list of
refs, `conditions.ref_name.exclude` as a list of refs and `bypass_actors` as a
list, and its name has no leading or trailing white space; a file that does not
is refused before anything is read or written.

- Merging: squash is the only merge method, the squash commit subject is the
  pull request title with a blank body, auto-merge is on, and a merged branch is
  deleted.
- The `main-protection` ruleset covers the default branch and has no bypass
  actor. It forbids deleting the branch and non-fast-forward pushes, and
  requires a pull request that merges by squash.
- That ruleset requires the checks `lint`, `test`, `ssh-engine-integration`,
  `profile-build` and `pr-title`, each bound to the GitHub Actions app, without
  requiring the branch to be up to date.
- The `release-tags` ruleset covers the tags `refs/tags/devcontainer--v*`, the
  release tags of the plugin. It forbids updating and deleting a tag, so a
  release tag cannot be moved, and leaves creating one allowed, because the
  release workflow creates each tag. It has no bypass actor, so a release tag
  pushed in error can be moved or deleted only after the declaration sets this
  ruleset's enforcement to `disabled` and `make github-apply` is run, and the
  ruleset is set back to `active` and applied again afterwards.

The targets that act on the declaration:

- `make github-verify` reads the live settings with `gh api` and prints every
  difference, each naming its ruleset. A declared ruleset that does not exist
  live is one difference. A live ruleset the file does not declare is not one.
  It changes nothing, and make exits non-zero when the settings differ.
- `make github-apply RULESET_BACKUP=<path>` writes the declaration. It saves the
  live value of every declared repository setting and the live state of every
  declared ruleset to the path as JSON first (a ruleset that does not exist yet
  is saved as `null`), and refuses to run without a path or with a path that
  already exists, since a backup is never overwritten. The path reaches the
  command in the environment variable `RULESET_BACKUP` (`--backup-env`), never
  as shell text, so a path with shell syntax, such as a quote or a semicolon, is
  one path and runs nothing. The command refuses a variable that is not set or
  is empty, naming it, and `--backup <path>` takes the path itself for a caller
  that is not make. A path that holds a function call, such as `$(shell ...)`,
  is evaluated by `make` when it is given as an argument, so give such a path in
  the environment, and likewise a path that holds a dollar sign, because make
  expands a variable given as an argument. It refuses to turn
  auto-merge on unless the declared branch ruleset is active, includes
  `~DEFAULT_BRANCH`, excludes no ref and requires at least one status check,
  because auto-merge would otherwise merge a pull request that nothing
  checked. It writes only what differs, prints each step as it completes, and
  says so when nothing differs. It writes the rulesets in the order the file
  lists them and the repository settings after them when auto-merge is on,
  comparing the response GitHub gives to each write with the declaration and
  stopping if it differs, so auto-merge is never enabled before the checks that
  gate it are required; with auto-merge off it writes the repository settings
  first. It does not read the settings back after a write, because a read right
  after a write can still return the old state: what it did not write matched
  when it read first, and what it wrote is compared with the response to that
  write. It ends by saying that the responses matched, not that the live
  settings were verified; `make github-verify` reads them. A response that is
  empty or not JSON is an error that names the write. When a step fails it
  names the writes already made and the backup path, and a write that was sent
  and not confirmed is reported as `attempted, outcome unknown: <write>`; that,
  like a response that differs from the declaration, ends with the instruction
  to run `make github-verify`, which shows what GitHub holds now.

Run as
`python3 -m gd_kit.github_settings verify --config config/github-settings.json`,
the module exits 1 on drift, 0 when the settings match and 2 for a bad
declaration or a failed call; `apply` exits 2 for any failure, with the cause on
standard error.

A declaration nested more than 32 levels deep is a bad declaration, and an
answer from `gh api` nested that deep is a failed call. Either is refused with
`nested too deeply` before it is compared or printed, and the message never
holds any of its content. The declared settings are eight levels deep.

The repository comes from `--repo`, else `GITHUB_REPOSITORY`, else the checkout
gh runs in. Only a ruleset the repository itself holds counts, so an
organization ruleset of the same name is never read or written, and a listing
that fills its one page is refused rather than guessed past.
`tests/test_github_settings_config.py` fails when a job that runs on
`pull_request` is neither a required check nor needed, directly or through other
jobs, by a job that is, so a red check could not merge, and when a required
check is reported by no such job, so nothing could ever merge. Adding a job to a
workflow that runs on pull requests means adding its name to the required checks
in the same change, unless a required job waits for it with `needs` and fails
when it does not succeed. [ADR 0002](adr/0002-autonomous-merge.md) records why a
pull request merges on its own once those checks pass.

The required check `test` is the job that joins the suite's slices. The suite
runs as the jobs `shard <n>`, one per entry of the matrix in
`.github/workflows/ci.yml`, each running `make coverage` for its slice and
uploading the coverage data it wrote. Those jobs are not required checks. `test`
needs all of them, downloads the data and runs `make coverage-combine`, which
fails unless the data of every slice is there and the combined total reaches the
floor. The check keeps the name `test` so the declaration above does not
change. GitHub counts a required check that was skipped as passed, and a job
whose `needs` failed is skipped, so `test` runs with `if: always()` and its
first step fails unless the result of the matrix is `success`. A slice that
failed, was canceled or was skipped therefore fails `test` and cannot leave it
green. `tests/test_ci_workflow.py` pins the `if`, that step and the `needs`,
and that the matrix lists exactly the slices the workflow's one declaration of
the count calls for.
