# Environment setup runbook

This runbook is the ordered sequence a fresh machine follows from nothing to a
verified devcontainer, with a verification step after each stage. It is written
so that neither a new developer nor an AI agent needs tribal knowledge:

- Every command is stated.
- Every check says what success looks like.
- Every failure names its own remedy.
- Nothing here asks you to improvise.

Every container is the container of one profile, a JSON file of names that lives
in the profiles repository, a git repository of your own that you clone onto
this Mac. [profiles.md](profiles.md) is the schema and every target that reads a
profile; this runbook is the order to do things in.

This runbook expands the README's quick start into full detail. The reference
material it points at rather than repeats:

- [profiles.md](profiles.md): what a profile declares, how a target selects one
  and what a push writes.
- [environment-files.md](environment-files.md): what each private file and every
  value in it is.
- [devcontainer.md](devcontainer.md): how the container is defined, provisioned
  and supplied with credentials.
- The [remote-docker README](../.devcontainer/remote-docker/README.md): the EC2
  engine itself.

One principle runs through the whole sequence: everything below runs on the
host, the Mac.

- The container never resolves a credential, never reads the keychain, never
  runs an AWS login of its own.
- Each value moves once, from the place only this machine holds it into the
  container.
- The container's shell startup does the rest.

## The whole sequence at a glance

```mermaid
flowchart TD
  subgraph mac["once on this Mac"]
    clone["1. clone this repository"] --> init["2. create the two\nprivate files"]
    init --> fill["3. fill the two\nconfiguration files"]
    fill --> profiles["4. get the profiles repository,\nset GD_PROFILES_DIR"]
    profiles --> keys["5. bind Shift+Enter"]
  end
  subgraph new["a new container"]
    create["6. create the profile"] --> secrets["7. declare the secrets\nin the profile"]
    secrets --> store["8. store the keychain items"]
    store --> validate["9. check this Mac"]
    validate --> save["10. save the profile\nin the profiles repository"]
    save --> build["11. build the container"]
    build --> open["12. open VS Code"]
    open --> login["13. sign in to Claude"]
    login --> verify["14. verify the container"]
  end
  subgraph change["changing a container"]
    diff["preview the change"] --> push["push it"]
  end
  subgraph day["every day"]
    list["list the profiles"] --> reopen["reopen a container"]
    reopen --> clean["clean one up"]
  end
  keys --> create
  verify --> change
  verify --> day
```

Which engine a container runs on:

> **Do I need the remote half at all?**
> The profile's `engine` field names the engine: this machine's, or a remote
> instance. Choose a remote one only if work should survive the laptop sleeping,
> being offline, or being a different laptop. The local engine alone covers
> everything else, and containers of both kinds run side by side. See "Remote
> engines" below.

## Prerequisites

The tooling is macOS-first: the keychain credential source and `make
keybindings` all assume it.

- Install and verify each tool before moving on.
- A missing tool fails later with the same install command, but earlier is
  cheaper.

- macOS
  - Install: (the machine you are setting up)
  - Verify: `uname -s` prints `Darwin`
- Docker engine + CLI (OrbStack)
  - Install: `brew install orbstack`
  - Verify: `docker info` reports a running engine
- VS Code + `code` command
  - Install: `brew install --cask visual-studio-code`, then Command Palette →
    "Shell Command: Install 'code' command in PATH"
  - Verify: `code --version` prints three lines
- git
  - Install: `xcode-select --install`
  - Verify: `git --version`
- uv
  - Install: `brew install uv`
  - Verify: `uv --version`
  - Python: the targets that run ruff, mypy, bandit and pytest through
    `uv run` use the series that `.python-version` requests, `3.14`, and CI
    reads the same file. uv uses a matching Python it finds on this Mac and
    downloads one when there is none; `UV_PYTHON` in your environment takes
    precedence over the file.
  - Dependencies: `uv.lock` is tracked. Those targets install the dependencies
    from the lock and stop with uv's own message when the lock no longer
    matches `pyproject.toml`, so after you edit the dependencies in
    `pyproject.toml`, run `uv lock` and commit the lock with the edit.
  - Time limit: `make test` and `make coverage` give each test, its fixtures
    included, `PYTEST_TIMEOUT` seconds, and `make help` lists the default. A
    test that runs longer fails by name with the stack of where it was waiting,
    and the run goes on with the tests after it. The limit ends a wait in Python
    code, in a test or a fixture, such as a subprocess wait, a socket or a thread
    join; it cannot end a call that never returns to Python (a blocking C call),
    a child started with `os.system`, code that blocks or ignores SIGALRM or
    catches `BaseException` in a loop, or a hang while pytest collects the tests.
    Set another limit on the command line (`make test PYTEST_TIMEOUT=300`) or in
    the environment. A `pytest` run by hand has no limit unless the variable is
    set. The value is a positive number of seconds: `0`, a negative number, `nan`
    or a word stops the run with a usage error that names the variable, and no
    value turns the limit off, so set a very large number for a limit that no
    test reaches.
  - Slices: `make test` and `make coverage` run every test unless
    `TEST_SHARD_INDEX` and `TEST_SHARD_COUNT` are set, on the command line
    (`make coverage TEST_SHARD_INDEX=2 TEST_SHARD_COUNT=4`) or in the
    environment. They then run one slice: the tests whose id is assigned to that
    index out of that count. The assignment is computed from the id alone, so a
    test stays in its slice when others are added or removed, and the slices
    are disjoint and together hold every test. Setting one variable without the
    other, a count that is not a whole number of at least 1, or an index outside
    1 to the count stops the run at once with a message that names the
    variable. There is no default count: the CI workflow declares it once and
    gives each runner of its matrix an index. A slice that selects no test ends
    with pytest exit status 5 (`no tests ran`) and fails the run, as when the
    count is far above the number of tests. Without pytest-xdist workers the
    summary line shows how many tests the slice deselected; with workers it does
    not, and the line `<n> workers [<m> items]` printed before the tests gives
    the number of tests the slice runs.
  - Sliced coverage: `make coverage` of a slice applies no coverage floor and
    prints no report. It writes its data to
    `coverage-shards/shard-<index>-of-<count>`, or to the folder that
    `COVERAGE_DATA_DIR` names. `make coverage-combine TEST_SHARD_COUNT=<count>`
    then checks that the folder holds the data of every slice, at any depth, and
    names each file that is missing, repeated, unexpected or unreadable. When the
    check passes it combines the data, prints the report and applies the same
    floor as `make coverage` over the whole suite.
- zsh
  - Install: ships with macOS
  - Verify: `zsh --version`
- aws CLI v2
  - Install: `brew install awscli`
  - Verify: `aws --version` prints `aws-cli/2…`
- azure CLI
  - Install: `brew install azure-cli`
  - Verify: `az version` prints a version and a set of module versions
- gcloud CLI
  - Install: `brew install google-cloud-sdk`
  - Verify: `gcloud version` prints a version
- gh
  - Install: `brew install gh`, then `gh auth login`
  - Verify: `gh auth status` reports a login
- devcontainer CLI
  - Install: `make devcontainer-cli`. It needs `npm` and no `sudo`, installs
    the version the Makefile pins as `DEVCONTAINER_CLI_VERSION` under
    `DEVCONTAINER_CLI_PREFIX` (`~/.local`) and checks that the CLI it left
    reports that version. On a GitHub runner it adds the folder to the path of
    the steps that follow; anywhere else it prints the folder to put on `PATH`.
  - Node.js: version 0.93.0 of the CLI, which the Makefile pins, declares that
    it needs Node.js 22.12 or later (`npm view @devcontainers/cli@0.93.0
    engines` prints it). The target does not check the version of Node.js, so
    install one that meets it before running the target.
  - Verify: `devcontainer --version` prints the pinned version
- jq
  - Install: `brew install jq`
  - Needed by: `make up PROFILE=<name>` and `make reopen PROFILE=<name>`,
    which read the workspace folder with it. A build does not need it.
  - Verify: `jq --version`
- coreutils, for `timeout`
  - Install: `brew install coreutils`, which on macOS installs it as `gtimeout`
  - Needed by: a build on a remote engine, which bounds the ask of the git
    credential helper ([Creating the
    container](devcontainer.md#creating-the-container)), a profile that sets
    `tool_ref` ([A pinned `tool_ref`](devcontainer.md#a-pinned-tool_ref) says
    which runs and why), and `make test` and `make coverage`, which run the
    tests of that build. Either name satisfies them.
  - Verify: `timeout --version` or `gtimeout --version`

Two of those need one more step beyond installation:

- The aws CLI needs a profile you can log into, because the `aws-export`
  credential source resolves through the host's own session:
  `aws sso login --profile <profile>` must succeed for the profile your
  profile's `aws.export` names.
- gh needs its login because the git credentials of the accounts a profile names
  resolve through git's credential helper on this machine, and `gh auth login`
  is one way to feed that helper for github.com. Git Credential Manager and the
  macOS keychain helper work the same way. Every account the profile names
  reaches the container; the Git credentials section of
  [devcontainer.md](devcontainer.md) explains how.

The azure CLI entry is needed only when azure engines are in play; a machine
that never targets one never runs it.

- `az login` must succeed before an azure engine is provisioned or connected to,
  because the relay token the forward presents and the state store's
  subscription lookup both resolve through that login.

The gcloud CLI entry is the same shape for gcp engines: needed only when one is
in play.

- `gcloud auth login` must succeed before a gcp engine is connected to, because
  the IAP tunnel is the gcloud CLI's own process and authenticates with the
  operator's ambient session.

Verify: every entry's command above answers without an error.

## 1. Clone the repository

```sh
git clone <this repository's URL>
cd general-dev
```

Verify: `git status` names the branch and reports a clean tree.

## 2. Create the private files

`make init` copies two gitignored files from their committed examples, never
overwriting a file that already exists:

- `shell.env`
- `devcontainer-environment-variables.json`

They hold identity and configuration. A credential is in neither: your profile
names it, in step 7.

- Both are private on purpose, since they name you.
- That is why `make init` copies them from examples instead of the repository
  shipping them directly.

Verify: `make init` prints `created` for each of the two, then lists the
placeholders still to replace.

Verify: a second run prints `already exists, left untouched` for every file,
which is the idempotence check.

## 3. Fill the two configuration files

Replace every `<PLACEHOLDER>` in the two configuration files:

- `shell.env`: developer name, git provider, default branch, proxy settings.
- `devcontainer-environment-variables.json`: the template input.

What each value does, ready-made prompts for delegating the filling to Claude,
and the macOS / Linux / WSL differences are all in
[environment-files.md](environment-files.md).

Verify: run `make init` again. It counts the `<...>` placeholders on the lines
of both files that are not `#` comments, and ends with
`[DONE] no placeholders left`, or lists exactly which remain, per file, until
then. A placeholder in a comment line is not counted, so a comment left as it
is holds nothing back. The line it ends with suggests
`make profile-init PROFILE=<name> FROM=<existing>`, which copies a profile
that exists, so on a profiles repository with no profile yet follow step 6
instead.

## 4. Get the profiles repository

The profiles repository holds one folder for each container,
`profiles/<name>/profile.json`, and is a git repository of your own. Clone the
one you have beside this checkout. When you have none, create an empty
repository on your git host and clone that: its first profile is step 6. Point
`GD_PROFILES_DIR` at the root of the clone, in the startup file of your shell
so every terminal has it:

```sh
export GD_PROFILES_DIR=<the root of your clone of the profiles repository>
```

- Neither `GD_PROFILES_DIR` nor `PROFILE` has a default, and neither is read from
  `shell.env`: both come from the environment or the command line, and a target
  that needs one says which is missing
  ([Selecting a profile](profiles.md#selecting-a-profile)).
- The directory must be inside a git repository, because a build reads the
  profile's saved state and its release tag from git history.

Verify: `git -C "$GD_PROFILES_DIR" rev-parse --show-toplevel` prints the root
of the clone. `make profile-list` prints a line for each profile in it once
it holds a `profiles` folder, and fails before, so it is the check of step 6.

## 5. Bind Shift+Enter (once per machine)

```sh
make keybindings
```

- Makes Shift+Enter insert a newline in every VS Code terminal, which Claude
  Code prompts need.
- It must run on the host because the VS Code window resolves keybindings where
  it runs, not inside the container; reload the window afterwards.
- Running `/terminal-setup` from a container terminal writes the binding where
  no VS Code process reads it, which is why it appears to do nothing.

Verify: in a VS Code terminal, Shift+Enter inserts a newline instead of
submitting the current prompt.

## 6. Create the profile

The first profile of a new profiles repository is written by hand, from the
example and with the account numbers filled in, then committed and pushed:
[The first profile](profiles.md#the-first-profile). Each later container
starts as a copy of a profile that exists:

```sh
make profile-init PROFILE=<name> FROM=<existing>
```

- It writes `$GD_PROFILES_DIR/profiles/<name>/profile.json` as a copy of the
  profile `<existing>`, such as `demo`, and nothing else. `FROM` names a
  profile in `GD_PROFILES_DIR` and in no other folder. It asks this machine
  for nothing, and it stages and commits nothing.
- The new name follows [the name grammar](profiles.md#schema-reference) and is
  not one that exists. A bad `PROFILE` or `FROM`, or a `GD_PROFILES_DIR` that is
  not a clone, stops it naming the variable, and it writes nothing
  ([Writing a profile](profiles.md#writing-a-profile)).
- The `gd-profile-create` skill does the same and interviews you for what
  differs.

Verify: the command prints `created <path>, a copy of the profile <existing>`,
then a `next:` line that names the steps below.

## 7. Declare the secrets in the profile

Edit the copy, `profiles/<name>/profile.json`: the accounts and their identities,
the organizations, `gh`, the names of the secrets, the AWS profiles and the
Claude provider. Every section is in
[profiles.md](profiles.md#schema-reference). This step covers the credentials:
the `secrets` of the profile ([profiles.md](profiles.md#secrets)), and the
session its `aws.export` names. The profile is a JSON file that names where each
value lives.

The copy also keeps what its source chose for the tools of the container, which
this step leaves as it is unless the container needs other tools:
[`bundles`](profiles.md#bundles) names the optional sets of tools the image
installs, and [`tool_ref`](profiles.md#tool_ref) names the release of this
repository its image is built from.

- No value is ever written into the profile.
- The profile names where each value lives, and the push resolves it.

An excerpt of a profile shows one of each:

```json
{
  "secrets": {
    "EXAMPLE_API_TOKEN": {
      "source": "keychain"
    }
  },
  "aws": {
    "export": ["example-dev"]
  }
}
```

What each does:

- A secret: a value stored in the macOS keychain.
  - By default the item is addressed as service `devcontainer/<project>/<NAME>`,
    where `<project>` is the project name, `general-dev`, so one project's items
    cannot collide with another's.
  - Optional `service` and `account` labels override that default for a
    credential that already lives somewhere else.
  - In the container the credential is exported under its secret name.
  - Store the item with `make creds-init PROFILE=<name>` in the next step.
- `aws.export`: the session credentials `aws configure export-credentials`
  prints on this machine, for the one profile it names (an empty list exports
  none).
  - In the container it becomes the three standard AWS variables, so every SDK
    and the aws CLI pick the session up.
  - It expires with the session; a fragment past expiry exports nothing and says
    so (see Troubleshooting).
- The accounts of `github`: the credentials git's own helper holds on this
  machine for each account the profile names.
  - Inside the container they seed `~/.git-credentials` and
    `~/.config/git/config` and export no variable.
  - Git reads them through its own helper; copying them into the environment
    would only widen their exposure.

A credential's name has a grammar and some names are refused:
[Credential names and keychain
items](environment-files.md#credential-names-and-keychain-items).

The provider keys the Claude providers read, both optional per provider: add a
keychain secret for the key of the provider `claude.provider` names.

- `ZAI_API_KEY`: the `zai` provider's template runs `printenv ZAI_API_KEY` as
  its `apiKeyHelper`.
- `OPENROUTER_API_KEY`: the `openrouter` provider's template runs
  `printenv OPENROUTER_API_KEY` as its `apiKeyHelper`.
- A provider whose key secret is absent fails the request instead of falling
  back; [profiles.md](profiles.md#cross-field-rules) lists which Claude
  providers need a secret.

The schema is [profiles.md](profiles.md#schema-reference), and no key has a
default. The scanner that compares each keychain value with what is about to be
committed is [The secrets
scanner](environment-files.md#the-secrets-scanner).

Verify (validates the whole profile fail-fast, no container needed):

```sh
make profile-check PROFILE_FILE=<path to the profile.json>
```

Success prints `approved: <name>` and exits 0.

Verify: an invalid profile exits non-zero listing every problem in the file at
once, each naming its place in the document.

## 8. Store the keychain items

Commit the new profile on a branch of your clone first. This step is the first
to select the profile as a container target does, and the selection stops with
`has no commit yet` for a folder that no commit has touched, with no override
to help. The commit need not be pushed: the push and the pull request are step
10.

```sh
make creds-init PROFILE=<name>
```

- Prompts once per keychain secret the profile names whose item does not exist
  yet or holds an empty password, then stores it, over the empty item when
  there is one under the account it stores under; the prompt shows the keychain
  service it will store under, and typed input is not echoed.
  [Host credentials](environment-files.md#host-credentials-hostcreds) says what
  it does with an item it cannot read, and with an empty one under another
  account.
- Items that already exist with a password are reported as `already present`
  and not re-asked.
- The value rides stdin into `security -i`, never a command-line argument,
  because an argument reaches the process table where any other user of this
  machine can read it.

The automation path feeds exactly one named credential from stdin, with the
value never appearing in the command line:

```sh
printf '%s' "$ZAI_API_KEY" |
  make creds-init PROFILE=<name> CREDS_INIT_ARGS='--stdin ZAI_API_KEY'
```

One trailing newline is stripped; an empty value, or one containing a line
break, is an error rather than a stored credential.

Verify: the command prints `stored: <names>` and/or `already present: <names>`
and exits 0.

## 9. Check this Mac

```sh
make profile-validate PROFILE=<name>
```

A push resolves each value on this machine and stops at the first one it cannot
find, so this target asks for all of them first. It validates the profile as
`make profile-check` does, then asks this machine for every item the profile
names, and needs no container.

- It prints `READY <item>` for each item that is there.
- It prints `MISSING <item>: <problem>. Fix: <command>` on standard error for
  each one that is not. The fix for a keychain item is
  `make creds-init PROFILE=<name>`, and for a profile whose folder no commit
  has touched the fix line says to commit the folder first, as step 8 does; for
  an account that is not signed in, `gh auth login --hostname github.com` as
  that account; for an AWS session, `aws sso login --profile <aws-profile>`.
- It reads the profile as its file stands, so an edit is checked before it is
  committed, and no line holds a value
  ([Checking this machine](profiles.md#checking-this-machine)).

Verify: the last line is `approved: <name>` and the exit code is 0. It prints
that line only when nothing is missing.

## 10. Save the profile

A build and a push read the profile from the profiles repository as it is
committed. They refuse a profile folder with uncommitted changes or commits that
are not pushed, so a container never records a ref that does not describe the
file it was built from
([Selecting a profile](profiles.md#selecting-a-profile)).

- Open a pull request in the profiles repository titled
  `feat(<name>): add the profile`.
- When it has merged, pull it into your clone of the profiles repository.
- The first profile of a new profiles repository has no pull request: the
  branch you pushed is the repository's only branch, so nothing is left to open
  one against, and the pushed branch is the saved state
  ([The first profile](profiles.md#the-first-profile)).
- The ref the container records is the last commit that touched the folder, or
  the highest `profiles/<name>/vX.Y.Z` tag on that commit when it has one. A
  tag that sits on a later commit is not the ref
  ([Selecting a profile](profiles.md#selecting-a-profile)).

Verify: `make profile-list` shows the profile with the state `absent`, and
`git -C "$GD_PROFILES_DIR" status --short profiles/<name>` prints nothing.

## 11. Build the container

```sh
make build PROFILE=<name>
```

- The profile's `engine` field picks the engine, so the same command builds on
  this machine's engine or on a remote instance's. A remote engine needs its
  forward open first (see "Remote engines").
- The build clones into the volume `general-dev-<name>`, builds the image, runs
  postCreate and pushes the profile into the container as its last step. On this
  machine's engine the clone is made from this checkout, so the commits
  reachable from the checked-out branch are in the container whether or not they
  are pushed; a remote engine clones origin, so only what is pushed is. A
  profile that sets `tool_ref` is the exception: it clones origin at that ref on
  every engine, and [A pinned `tool_ref`](devcontainer.md#a-pinned-tool_ref)
  says what that build needs and changes.
- The image installs the core and the [`bundles`](profiles.md#bundles) the
  profile selects, and the container records the bundles and the ref, which is
  what lets a later `make profile-diff PROFILE=<name>` find a difference.
- The push is the one `make push-creds PROFILE=<name>` runs by hand. It resolves
  each value on this machine, writes one `<NAME>.env` fragment per secret into
  `~/.hostcreds/` inside the container, writes the git and `gh` accounts, the
  AWS config and the Claude settings the profile declares, and checks
  everything it wrote before reporting success, with the modes it sets
  ([Pushing a profile](profiles.md#pushing-a-profile)).
- The build refuses to start if a container for this profile already exists on
  the engine (`make rebuild PROFILE=<name>` replaces one deliberately), and
  blocks, exit code and all, until the container is actually up.

A rebuild wipes the credentials by design: `~/.hostcreds` lives in the
container's own filesystem, not a volume, so a rebuilt container starts with
none.

- The build that creates the container pushes a fresh set as its last step, and
  `make push-creds PROFILE=<name>` pushes it again, after the keychain holds a
  rotated value ([Rotating a
  credential](environment-files.md#rotating-a-credential)) or after an SSO
  login.
- There is nothing to restore by hand, ever.

`make up PROFILE=<name>` gets a profile working from any state: it opens a
remote engine's forward, builds the container or starts it, pushes the profile
into a container that exists, and opens VS Code.

Verify: the command exits 0 after printing
`the profile is in the container` and `container is up`.

Verify: `make status` shows the container of this profile, running.

## 12. Open VS Code

```sh
make reopen PROFILE=<name>
```

Seeds the VS Code server the window will need (so the first attach does not
transfer ~200 MiB over the connection) and opens the workspace attached to the
container by its name, on the local engine and on a remote one alike. The window
is attached to that container only, so containers of other profiles each have a
window of their own.

Verify: the window opens on `/workspaces/general-dev` and a terminal lands in the
shared tmux session.

Verify: `echo $DEVCONTAINER` prints `true`.

## 13. Sign in to Claude

A profile whose `claude.provider` is `anthropic-oauth` signs in once for each
container. In a terminal of the window, run `claude`, then `/login`, and finish
the sign-in in the browser.

- The login is stored in the volume `general-dev-<name>-claude`, which outlives
  the container ([what a rebuild and a clean do with
  it](devcontainer.md#one-container-for-each-profile)).
- The other providers need no login: they read a key the push delivered or an
  AWS session. [devcontainer.md](devcontainer.md#claude-code) says what each
  provider sets.

Verify: `claude -p "reply ok"` answers.

## 14. Verify the container

```sh
make verify-container PROFILE=<name>
```

Checks inside the container each item the profile declares, printing one PASS
line per check.

- The checks: each file the push writes exists, is not empty and has its mode;
  a file that holds no secret is exactly what the profile renders; the git store
  answers for every account with no VS Code window attached; `gh` is signed in
  as each account; the commands of each bundle the profile selects are found in
  the container user's login shell, and none of a bundle it leaves out
  (`PASS bundle <name>` and `PASS no bundle <name>`); `~/.git-credentials` and
  `hosts.yml` hold no GitHub token in an entry the profile does not declare;
  and nothing is in the container that the profile does not declare, nor any
  bundle or ref that differs from what the container was built with
  ([Verifying](profiles.md#verifying)).
- Any FAIL names its item and the problem, never a value, and the exit code is
  non-zero. After the count of failures it prints the command that fixes each
  group, `make push-creds PROFILE=<name>` for what a push writes and
  `make rebuild PROFILE=<name>` for a bundle, the ref or a token in the block
  of another host of `hosts.yml`. An account of `gh` that is named by something
  that is not a GitHub user name is one a push refuses, and the person removes
  its entry from `hosts.yml` in the container by hand or rebuilds
  ([Signing an account out](profiles.md#signing-an-account-out)). A container
  built before bundles were recorded fails `bundles (not recorded)` until it is
  rebuilt once ([the upgrade
  note](environment-setup.md#a-container-built-before-bundles-were-recorded)).
- There is no check whose failure is silent, and a `PASS` has limits: it proves
  files, modes, text, git's answers and what a login shell and the clock say of
  the provider's credential, not that the provider accepts it ([what each check
  proves](profiles.md#verifying)).

Verify: every line prints PASS and the command exits 0.

At this point the container is complete.

## Changing a container

A container follows its profile, and a change to a secret needs no rebuild.

1. Edit the profile in the profiles repository, and save it as in step 10.
2. `make profile-diff PROFILE=<name>` lists what a push would add, change or
   remove, by section and name. It reads the container and changes nothing, so
   it also checks an edit before it is saved.
3. `make push-creds PROFILE=<name>` makes the container match the profile. It
   refuses a profile with unsaved changes, which the preview in step 2
   accepts, so save the profile first. A secret removed from the profile is
   removed from the container, and a secret another profile holds is
   untouched.

A shell that was open before the push keeps the environment it started with, so
open a new one to see a change. A tmux session keeps its environment the same
way.

A change a push cannot make, such as `bundles` or `tool_ref`, is reported by
the push as needing a rebuild ([Entries that need a
rebuild](profiles.md#entries-that-need-a-rebuild)): run
`make rebuild PROFILE=<name>`; the Claude login and history are kept
([why](devcontainer.md#one-container-for-each-profile)). Either way, commit the
change to the profile through a pull request.

## Every day

- Every profile and the state of its container, on every engine:
  `make profile-list`
- A container's window: `make reopen PROFILE=<name>`
- A shell inside the container, as the container user: `make exec PROFILE=<name>`
- What state is anything in: `make status` (read-only, every profile's container
  on the active engine), `make list-containers` (every engine at once)
- Pause and resume a container: `make stop PROFILE=<name>`,
  `make start PROFILE=<name>` (the checkout survives either)
- Work that exists nowhere else: `make check PROFILE=<name>` lists each
  uncommitted change, branch with no upstream, unpushed commit, stash and
  unpushed tag in the container's workspace ([Guarding unpushed
  work](devcontainer.md#guarding-unpushed-work))
- Refresh pushed credentials after an SSO re-login, or once the keychain holds a
  rotated value ([Rotating a
  credential](environment-files.md#rotating-a-credential)):
  `make push-creds PROFILE=<name>` (`make up PROFILE=<name>` does it too, plus
  its own engine checks)
- Rebuild from scratch: `make rebuild PROFILE=<name>` (credentials re-push
  automatically, see step 11)
- Remove a container and its volumes: `make clean PROFILE=<name>`. It runs the
  unpushed-work guard first, and refuses while the workspace holds work that
  exists nowhere else. What it does with no container is [a volume with no
  container](devcontainer.md#a-volume-with-no-container).

## Upgrading from before profiles

A checkout that built containers before profiles meets the following on its
first build of this release. Each item says what is seen and what ends it, and
none of them needs more than these steps.

- A file under `.devcontainer/` that the build cannot account for. The build
  refuses while `.devcontainer/` has uncommitted changes, and lists each path.
  A path marked `??` is not tracked: one that you did not write, and that no
  current release makes, is read by nothing, so delete it and build again. A
  change you made on purpose is committed first, or `ALLOW_UNSAVED=1` builds
  with the files as they are.
- Two private files that an earlier release's `make init` made besides the two
  this release makes: one listed the AWS profiles and one the host
  credentials. A profile holds both now ([profiles.md](profiles.md)), and
  nothing reads them, so they can be deleted.
- A container that an earlier release built, which belongs to no profile. No
  target removes it, so it goes first, with docker.
  - The `docker` commands here act on the active docker context. A container
    that an earlier release built on a remote engine is on that engine, which
    the local one does not find, so point docker at it first with
    `make remote INSTANCE=<name>`, naming the instance that `make profile-list`
    shows under ENGINE for a container it lists, or the instance you built it
    on otherwise, and back with `make local` afterwards.
  - A checkout cloned into the default folder `general-dev` has a container
    with the project label `general-dev`, so it is found: `make status` shows
    it as `Profile  none, built before profiles`, and `make profile-list` as
    `unknown profile`. `make clean ALL=1 CONFIRM=destroy` would remove it, and
    the container of every profile with it.
  - A checkout cloned into a folder with another name has a container with
    the project label of that name, so no target lists it. Find it with
    `docker ps -a --filter label=devcontainer.project`.
  - Look in its workspace volume for work that exists nowhere else, then remove
    the container with `docker rm -f <container>`, and then its volumes with
    `docker volume rm <volume>`.
- A volume named `general-dev-<branch>` that an earlier release made. A
  profile of the same name has the workspace volume `general-dev-<name>`, so
  its build refuses while the old one exists. Docker does not remove a volume
  that a container mounts, stopped or not, so the container above is removed
  first, and then `docker volume rm <volume>` removes the volume. So does the
  `make clean PROFILE=<name> ALLOW_UNPUSHED=1` that the refusal names, once no
  container holds it ([a volume with no
  container](devcontainer.md#a-volume-with-no-container) says why
  `ALLOW_UNPUSHED=1` is needed).
- Keychain items stored under the old service. The default service is
  `devcontainer/general-dev/<NAME>`, with the project name this repository
  pins where an earlier release put the name of the folder it was cloned into,
  so an item stored under another folder's name is not found and
  `make profile-validate PROFILE=<name>` lists it as missing. Run
  `make creds-init PROFILE=<name>` again to store it under the new service, or
  give the secret the old `service` in the profile ([Credential names and
  keychain items](environment-files.md#credential-names-and-keychain-items)).
- The profile map that earlier releases published. The `make push-secrets` of
  those releases wrote it to the store of an EC2, Azure or Google Cloud engine
  as a Parameter Store parameter, a Key Vault secret or a Secret Manager
  secret, beside `shell.env`. Nothing reads it. The `make push-secrets` of this
  release removes that one entry, by its exact name, from the store it still
  publishes to (Secret Manager), once it has published
  `shell.env`, and prints one line that says `removed` or, when the entry is
  not there, `absent`, so a second run is safe. `make instance-deploy` runs it
  too. An SSH engine has no store, and none of this runs for it; an EC2
  instance's store is no longer written at all, an azure instance's store copy
  of the configuration is no longer written or read, and the entries existing
  instances of either kind still hold are the work of issue #84, which owns
  the leftovers in existing instances.
  - A build or a rebuild that publishes `shell.env` removes nothing, so a store
    that refuses the removal cannot fail it. `SECRETS_PUBLISH_ONLY=1 make
    push-secrets` publishes and removes nothing in the same way, for an operator
    who may not delete the entry; any other value than 0 or 1 stops the run.
  - It needs the permission to delete that one entry (and, in a Key Vault, to
    list the secrets by name). A store that answers with a failure, such as a
    denied permission, stops the run with the cause and exits non-zero after the
    publish has succeeded, and is never reported as `absent`. Fix the cause and
    run `make push-secrets INSTANCE=<name>` again.
  - A Key Vault keeps a deleted secret in a soft-deleted state, since soft
    delete cannot be turned off. It serves no value there and holds the name
    until it purges the secret, on the date in parentheses after `removed` in
    the line. The removal does not purge, because a purge is permanent and a
    vault with purge protection refuses it; `az keyvault secret purge` ends the
    wait where the vault allows it. The removal checks after the delete that
    the vault no longer lists the secret, so the second run reports `absent`.
  - `make instance-destroy` of a Google Cloud instance whose engine address
    record is missing lists the secret among those to delete by hand, with
    their `gcloud secrets delete` commands.

## Upgrading from a release before 2.0.0

The releases before this one are 1.0.0 and 1.0.1. Release 2.0.0 is a breaking
change. An upgrade asks three things of you before anything is rebuilt.

- Move the profiles repository's pin of gd-kit to release 2.0.0 or later before a
  profile holds `bundles` or `tool_ref`: an earlier gd-kit refuses either key as
  an unknown key ([Schema reference](profiles.md#schema-reference)).
- Delete by hand the link `~/.claude/skills/general-dev-skills`, if it is there.
  Release 0.1.0 made it for Claude Code when its `skills-install` target ran at
  its default scope, and no later release made it. No target removes it now, and
  [ADR 0006](adr/0006-remove-the-skills-targets.md#consequences) says why.
- A profile that leaves `bundles` out gets less than a container of those
  releases held: the Google Cloud CLI is in the `gcp` bundle, the Python tools
  are in the `python` bundle, and `black`, `flake8`, `yapf`, `pydocstyle`,
  `pycodestyle` and `pylint`, which those releases installed in every
  container, are in no bundle, since Ruff replaces them.
  [`bundles`](profiles.md#bundles) says what each bundle holds. Those releases
  built on Ubuntu 24.04 with Python 3.14 and Node 25, and a build takes the
  latest Ubuntu LTS and Node LTS and the newest Python line its feature can
  verify ([Versions](devcontainer.md#versions)).

A container built by either release records no bundles, which the first item
below says how to end, and a push of release 1.0.0 revoked a token, which the
second item says how to repair.

### A container built before bundles were recorded

A container built before bundles were recorded, which is a container of any
release before 2.0.0 (1.0.0 and 1.0.1), records no bundles and no `tool_ref`,
since those releases had neither. The records are
[`DEVCONTAINER_BUNDLES` and `DEVCONTAINER_TOOL_REF`](devcontainer.md#creating-the-container),
which a build of release 2.0.0 or a later one sets in every container.

- What is seen: `make profile-diff PROFILE=<name>` prints `~ bundles (not
  recorded) (needs a rebuild: make rebuild PROFILE=<name>, which records it)`,
  and `make verify-container PROFILE=<name>` fails with `FAIL bundles (not
  recorded): the container was built before bundles were recorded, and only a
  rebuild records them`. [Entries that need a
  rebuild](profiles.md#entries-that-need-a-rebuild) says what the two lines
  mean.
- What ends it: one rebuild, after a check of what it would remove.
  - Run `make check PROFILE=<name>` first. It lists, in the container's
    workspace, each change that is not committed, each branch with no upstream,
    each commit that no remote holds, each stash and each tag whose commit no
    remote ref contains.
  - Then run `make rebuild PROFILE=<name>`. It removes the container and its
    workspace volume, which holds the only copy of what the check listed, so it
    refuses while the check finds work that is not pushed, and
    `ALLOW_UNPUSHED=1` goes past that guard and discards the work
    ([Guarding unpushed
    work](devcontainer.md#guarding-unpushed-work)). The Claude state volume,
    which holds the login and the history, is kept, and the new container
    records the bundles of its profile and the record of them.

### A token revoked by release 1.0.0

Only release 1.0.0 did this. A push of that release that dropped an account from
a profile signed the account out of the container with `gh auth logout`, which
revokes the account's token on GitHub. The container held a copy of the token
that this machine holds for the account, so the sign-in of that account on this
machine ended with it. Release 1.0.1 and the later ones sign out locally and
revoke nothing ([Signing an account out](profiles.md#signing-an-account-out)).

- What is seen: `gh auth status` on this machine reports `Failed to log in` for
  the account that was dropped, and `gh api user` answers
  `HTTP 401: Bad credentials`. The accounts that stayed in the profile are not
  affected. The same push also left `~/.git-credentials` in the container
  empty.
- What ends it: sign the account in again on this machine with
  `gh auth login --hostname github.com`, then run
  `make push-creds PROFILE=<name>`, which writes the credentials again.

## Upgrading from a release before 3.0.0

The releases before 3.0.0 are 1.0.0, 1.0.1 and 2.0.0. Release 3.0.0 is a
breaking change. An upgrade asks four things of you, each of what it names
only, so a profile and a container of release 2.0.0 that none of them names
need nothing.

- A profile whose `tool_ref` is older than `devcontainer--v2.0.0` must pin
  `devcontainer--v2.0.0` or a later release instead, which is every profile that
  pins `devcontainer--v1.0.0` or `devcontainer--v1.0.1`. A build refuses the
  older ref with `tool_ref '<ref>' is older than devcontainer--v2.0.0, the
  oldest release this tool builds from`, since the config of those releases has
  no `bundles` folder and [no build accepts such a
  config](profiles.md#cross-field-rules) ([`tool_ref`](profiles.md#tool_ref)).
  A build also refuses a release before `devcontainer--v3.4.3`, so pin that one
  or a later release
  ([the refusal](devcontainer.md#a-build-refuses-an-interpreter-the-feature-did-not-verify)).
- A profile that holds the section for the second agent, which a gd-kit before
  2.0.0 requires, fails as an unknown key, listed with the other problems of the
  file. Delete the section, and when the profiles repository pins a gd-kit
  before 2.0.0, move that pin to 2.0.0 or later in the same change, since the
  older gd-kit requires the section and 2.0.0 and later refuse it ([Schema
  reference](profiles.md#schema-reference)).
- A container that a 2.0.x release built from a `tool_ref` older than
  `devcontainer--v2.0.0` cannot be started or rebuilt: the targets `up`,
  `reopen`, `build` and `rebuild` each resolve the ref and refuse it as the
  first item says. The target `verify-container` does not resolve the ref, and
  now fails that container with a `FAIL no bundle <name>` line for each bundle
  the profile leaves out whose commands the container holds, such as `gcp` and
  `python`, since the probe no longer excuses the commands that those configs
  installed in every container. To end it, pin `devcontainer--v3.4.3` or a
  later release in the profile, then run `make check PROFILE=<name>` and
  `make rebuild PROFILE=<name>`, as [A container built before bundles were
  recorded](environment-setup.md#a-container-built-before-bundles-were-recorded)
  describes.
- A consumer that pins the plugin by a semver range must raise the range to
  include 3.x, since a new major does not arrive through a range ([Releasing the
  plugin](skills.md#releasing-the-plugin)).

## Remote engines

A profile runs on a remote engine when its `engine` field is
`{"instance": "<name>"}`, and the instance `<name>` is one of the engines below.
Steps 1 through 10 are the same for it: the profile's secrets, the keychain items
and the keybinding are properties of this machine, not of either engine.

From step 11 on, the engine has to exist and its forward has to be open, which
the lifecycle below describes. `make up PROFILE=<name>` opens the forward as part
of getting the container working.

- The certificate material's reference half is
  [devcontainer.md](devcontainer.md)'s "Certificate lifecycle" section.
- The per-instance deployment file's contract is
  [remote-instances/README.md](../remote-instances/README.md).
- The credential push needs no remote variant at all: it rides whichever docker
  context the run addresses, so the very same `make push-creds PROFILE=<name>`
  step delivers the same fragments to a remote engine's container, whichever
  kind it is.

### The lifecycle at a glance

One remote engine per project under `remote-instances/`; the instance name is
the project name (e.g. `acme`).

The `make help` INSTANCES group drives every stage:

- Scaffold (no EC2 exists yet)
  - Command: `make instance-init INSTANCE=<project>`
  - What it does: Writes `remote-instances/<project>/terragrunt.hcl`; never
    deploys
- Edit the deployment
  - Command: edit the file `instance-init` wrote
  - What it does: Instance type, volume sizes, availability zone, tags, AMI
- Provision and converge
  - Command: `make instance-deploy INSTANCE=<project>`
  - What it does: Terragrunt apply, id link, trust chain where missing, secret
    push
- Open the forward
  - Command: `make remote INSTANCE=<project>`
  - What it does: Opens the SSM forward as a background daemon, points docker at
    the engine; returns once docker answers through it
- Build and open
  - Command: `make build PROFILE=<name>`, then `make reopen PROFILE=<name>`, for
    a profile whose `engine` is `{"instance": "<project>"}`
  - What it does: Clone origin into a volume on the engine, build, run
    postCreate, push the profile, attach VS Code
- Day to day
  - Command: `make status` and `make list-containers` (the every-engine view);
    `stop`, `start` and `exec` with `PROFILE=<name>`
  - What it does: Container lifecycle; the checkout survives all of it
- Pause to save cost
  - Command: `make instance-stop INSTANCE=<project>`, later
    `make instance-start INSTANCE=<project>`
  - What it does: Stops and starts the instance's VM (the EC2 one here);
    containers, volumes and checkouts survive
- Retire
  - Command: `make instance-destroy INSTANCE=<project>`
  - What it does: Terragrunt destroy plus cleanup of parameters (EC2),
    certificates, context and id

- `make list-instances` reports every configured instance's live state at any
  point: EC2 state, recorded id, Parameter Store and certificate material,
  forwarded port, docker context.
- The probes are kind-aware.
- An ssh engine (one declared by a `remote-instances/<name>/engine.json`
  manifest; see the ssh transport in devcontainer.md) runs no EC2 probe at all
  and answers one reachability probe instead, reported as `ok` or `unreachable`
  in the same STATE field.
- An azure engine answers with its VM power state and its Key Vault TLS
  material, the record's VM name standing in for the EC2 id, with the probes its
  kind does not have dashed.
- A gcp engine answers the same way from its own platform: its VM status and its
  five Secret Manager secrets, the record's VM name standing in for the EC2 id,
  with the probes its kind does not have dashed.
- `make instance-status INSTANCE=<name>` narrows the report to one instance.
- The targets that accept `INSTANCE=<name>` also take `ALL=1` for every
  configured instance at once.

The container side mirrors both shapes.

- `make list-containers` sweeps every engine (the local one plus every
  configured instance's) and reports one line per container this project's label
  owns, with per-engine reachability.
- An engine that cannot answer names itself and the sweep keeps going; the exit
  code says whether every engine answered.
- The lifecycle targets take `ALL=1` in place of `PROFILE` for the fleet form,
  one engine after the other, fail-fast on the first that cannot answer; the
  fleet form of `clean` additionally requires `CONFIRM=destroy`.
- The targets that act on one container take `PROFILE=<name>`, and the profile
  names the engine; `make status` and `make list-containers` need none.

### The ssh engine path

- An EC2 instance is one kind of remote engine.
- Another kind is any machine reachable over SSH that runs Docker: a Linux
  daemon through its socket or a TCP endpoint, or Windows through Docker
  Desktop's exposed TCP endpoint.
- The whole engine is one `remote-instances/<name>/engine.json` manifest.
- No AWS value exists behind it anywhere: no Terragrunt deployment, no state
  bucket, no Parameter Store prefix, no certificates, no instance role.
- The ssh transport in [devcontainer.md](devcontainer.md)'s "Transport" section
  carries the docker API to it over a managed ssh local forward instead of an
  SSM session.

The lifecycle is five targets:

- Scaffold the manifest:
  `make engine-init INSTANCE=<name> HOST=<host> USER=<user>` (`PORT=` and
  `DOCKER_ADDR=` optional; a Windows engine needs Docker Desktop exposed and
  `DOCKER_ADDR=tcp://localhost:2375`)
- Prove reachability: `make engine-verify INSTANCE=<name>`: opens the forward,
  handshakes docker through its context, closes the forward, prints the versions
- Open the forward: `make connect-start INSTANCE=<name>`, which leaves the
  machine-wide docker context alone (`make remote INSTANCE=<name>` opens it and
  also makes the engine's context the active one); the engine's own kind selects
  the transport, so an ssh engine needs no variable. An explicit
  `DEVCONTAINER_TRANSPORT` that contradicts the kind is refused naming the
  conflict
- Build: `make build PROFILE=<name>`, for a profile whose `engine` names the
  instance
- Retire: `make engine-remove INSTANCE=<name> CONFIRM=remove`, refused while a
  project container still exists on the engine

- Configuration reaches such an engine's container through the volume, not a
  store: the build seeds the transformed payload straight into the freshly
  cloned workspace (fresh on every rebuild), the same way an EC2 build seeds it.
- `make push-secrets` refreshes `shell.env` in the running container over
  stdin, so a config change needs no rebuild.
- Both channels and their guarantees are in [devcontainer.md](devcontainer.md)'s
  "Secrets model" section.
- `gd-engine-ssh` drives this whole path for an agent.

### The Azure engine path

- An EC2 instance is one provisioned kind of remote engine.
- Another provisioned kind is an Azure virtual machine.
- Like the EC2 kind, this repository provisions it through Terragrunt, but
  against a different cloud and a different transport.
- The deployment creates the resource group, the virtual network and subnet, the
  platform unit (a zero-inbound network security group, a user-assigned managed
  identity, the instance's Key Vault, and the relay namespace and hybrid
  connection), and the VM itself with its root and data disks.
- The instance carries no public IP and no SSH surface anywhere: the docker API
  travels over the relay hybrid connection, whose listener end is a unit on the
  VM dialing *outward* to the relay service, and whose sender half is the
  laptop's forward, authorized by Entra and carrying the same mTLS docker API.
- State storage is one Azure storage account per instance behind the azurerm
  backend, ensured on the first Terragrunt run: the azure counterpart of the
  per-instance S3 bucket.

The lifecycle is the same targets the EC2 kind uses, selected by `CLOUD=azure`
at scaffold time:

- Scaffold the deployment:
  `make instance-init INSTANCE=<name> CLOUD=azure LOCATION=<location>`
  (`VM_SIZE=` optional; `REGION=` and `AMI=` are EC2-only inputs and refused on
  azure)
- Edit the deployment: edit the file `instance-init` wrote: VM size, volume
  sizes, CIDR blocks, tags; also add your Entra object id to
  `relay_sender_object_ids` and `keyvault_officer_object_ids`
- Provision and converge: `make instance-deploy INSTANCE=<name>`: Terragrunt
  apply; provisions the platform unit and VM, carries your two object-id grants
  in as role assignments on the namespace and the vault, records the relay
  address record, publishes and installs the daemon's TLS material (the
  configuration itself needs no push: the build seeds it into the container's
  workspace volume)
- Open the forward: `make connect-start INSTANCE=<name>`, which leaves the
  machine-wide docker context alone (`make remote INSTANCE=<name>` opens it and
  also makes the engine's context the active one); the engine's own kind selects
  the relay transport, so an azure engine needs no variable
- Build and open: `make build PROFILE=<name>`, then
  `make reopen PROFILE=<name>`, for a profile whose `engine` names the instance
- Pause to save cost: `make instance-stop INSTANCE=<name>`, later
  `make instance-start INSTANCE=<name>` (deallocate and restart the VM;
  containers, volumes and checkouts survive)
- Retire: `make instance-destroy INSTANCE=<name>`: Terragrunt destroy plus
  cleanup of the local record, context and certificates; the state store
  survives, like the EC2 bucket

The object-id edit is the one input an azure scaffold cannot fill in for you,
because it names you:

- `relay_sender_object_ids` grants your Entra identity the Relay Sender role on
  the namespace: the right to open the sender half of the hybrid connection the
  forward rides.
- `keyvault_officer_object_ids` grants Key Vault Secrets Officer on the vault:
  the right to publish the instance's TLS material and secrets into it.
- An empty list provisions fine and simply leaves the connect and the push with
  no grant to stand on.
- Find your id with `az ad signed-in-user show --query id`.

The connect flow differs from the SSM one in two ways worth knowing:

- The VM-side listener stops itself when idle (Azure bills listener-hours while
  a hybrid connection has a connected listener), so opening the forward first
  starts it again with one `az vm run-command invoke`.
- On a freshly started VM that cold start can take tens of seconds; the connect
  flow waits behind it deliberately rather than letting the first docker call
  die.
- The sender's credential is an Entra token rather than an AWS SSO session, and
  it lives roughly an hour.
- A 401 partway through a workday is remedied the same way the SSO expiry is:
  `az login`, then `make connect-refresh INSTANCE=<name>` re-opens the forward
  from its recorded command.
- `gd-env-setup-azure` drives this whole path for an agent.

### The Google Cloud engine path

- An EC2 instance and an Azure virtual machine are the first two provisioned
  kinds of remote engine.
- The third provisioned kind is a Google Cloud virtual machine.
- Like the azure kind, this repository provisions it through Terragrunt, but
  against a different cloud and a different transport.
- The deployment creates the custom-mode virtual network and subnetwork, the
  single ingress firewall rule (tcp on the daemon port from `35.235.240.0/20`,
  Google's documented IAP range), the Cloud Router and Cloud NAT that give the
  internal-only instance its egress path, the platform unit (a service account
  and the five per-instance Secret Manager secrets with their per-secret reader
  bindings), and the VM itself with its root and data disks.
- The instance carries no external IP and no SSH surface anywhere: the docker
  API travels over an IAP TCP tunnel the gcloud CLI opens, whose remote end is
  the VM's internal address and whose local end is one loopback port gcloud
  multiplexes for every docker call.
- The daemon binds every interface as rootless mTLS, because the tunnel
  terminates on nic0; the security boundary is the VPC's one ingress rule, not a
  bind address.
- State storage is one GCS bucket per instance behind the gcs backend, ensured
  before the first Terragrunt run: the gcp counterpart of the per-instance S3
  bucket and the azure storage account.

The lifecycle is the same targets the other provisioned kinds use, selected by
`CLOUD=gcp` at scaffold time:

- Scaffold the deployment: `make instance-init INSTANCE=<name> CLOUD=gcp
  PROJECT=<project-id> ZONE=<zone>` (`VM_SIZE=` optional, default
  `e2-standard-2`; the region derives from the zone; `REGION=` and `AMI=` are
  EC2-only and refused here)
- Edit the deployment: edit the file `instance-init` wrote: machine type, volume
  sizes, CIDR blocks, tags
- Provision and converge: `make instance-deploy INSTANCE=<name>`: Terragrunt
  apply; ensures the state bucket, provisions the network with its one rule and
  the NAT, the platform unit and the VM, writes the engine address record,
  pushes secrets
- Open the tunnel: `make connect-start INSTANCE=<name>`, which leaves the
  machine-wide docker context alone (`make remote INSTANCE=<name>` opens it and
  also makes the engine's context the active one); the engine's own kind selects
  the IAP transport, so a gcp engine needs no variable
- Build and open: `make build PROFILE=<name>`, then
  `make reopen PROFILE=<name>`, for a profile whose `engine` names the instance
- Pause to save cost: `make instance-stop INSTANCE=<name>`, later
  `make instance-start INSTANCE=<name>` (stop and start the VM; containers,
  volumes and checkouts survive)
- Retire: `make instance-destroy INSTANCE=<name>`: Terragrunt destroy plus
  cleanup of the local record, context, certificates and the five Secret Manager
  secrets; the state bucket survives, like the EC2 bucket

The connect flow is the gcloud one:

- The tunnel is gcloud's own process (`gcloud compute start-iap-tunnel`),
  authenticated with the operator's ambient `gcloud auth login` session: gcloud
  identity, then IAP, then the VM's nic0, then mTLS at the daemon.
- gcloud owns the token and the listener: there is no token cache of ours to
  refresh, and IAP ends idle sessions at roughly an hour while gcloud
  reestablishes the local listener on its own.
- An expired gcloud session kills the tunnel child; the remedy is
  `gcloud auth login`, then `make connect-refresh INSTANCE=<name>`.
- The boot-applied material model differs from the install-on-demand one the
  other kinds use: the VM's startup script fetches the TLS material at every
  boot, applies it only when its checksum has drifted from the published one,
  and restarts the daemon only then. A rotation reboots the daemon only on
  drift, and `make cert-install INSTANCE=<name>` waits on the guest attributes
  (`general-dev/tls-checksum`, `general-dev/provisioned`) that report the
  result.

Troubleshooting entries specific to this kind:

- **The tunnel child dies with an expired session.**
  - Symptom: `make connect-status INSTANCE=<name>` reports the daemon gone, and
    its log names an authorization failure.
  - Cause: the ambient gcloud session expired; the tunnel authenticates with it
    on every dial.
  - Fix: `gcloud auth login`, then `make connect-refresh INSTANCE=<name>`, which
    re-opens the forward from its recorded command with a fresh session.
- **The VM is TERMINATED.**
  - Symptom: every gcp probe dashes, or a connect names the VM not running.
  - Cause: the instance was stopped, deliberately with `make instance-stop` or
    by a project idle policy.
  - Fix: `make instance-start INSTANCE=<name>` starts the VM and waits for the
    startup script's `general-dev/provisioned` marker, then
    `make connect-refresh INSTANCE=<name>` re-opens the tunnel.
- **An attribute wait times out naming `general-dev/error` content.**
  - Symptom: `make cert-install INSTANCE=<name>` or
    `make instance-start INSTANCE=<name>` fails after its bounded wait, carrying
    the VM's own diagnostic from the `general-dev/error` guest attribute.
  - Cause: the VM's startup script failed at the step the diagnostic names,
    typically a missing secret, a denied binding or a metadata read.
  - Fix: resolve the named cause in the project (publish the material, repair
    the binding), then re-run the same command; the serial console carries the
    same log
    (`gcloud compute instances get-serial-port-output <vm> --zone <zone>`).
- **An idle tunnel drop mid-session.**
  - Symptom: a docker call hangs once and then answers, or
    `make connect-status INSTANCE=<name>` shows a fresh listener.
  - Cause: IAP ends idle sessions at roughly an hour, and gcloud reestablishes
    the local listener on its own.
  - Fix: none; keep working. A call that dies exactly at a drop boundary is
    retried by re-running it.

- `gd-env-setup-gcp` drives this whole path for an agent.

### What scaffold and deploy do

- `make instance-init INSTANCE=<name>` writes the one file a new instance
  requires, `remote-instances/<name>/terragrunt.hcl`, from a template carrying
  the default sizing and a freshly allocated CIDR block, then prints the
  commonly edited inputs.
- It never runs Terragrunt.
- The scaffold stays local to this checkout: `instance-init` also appends
  `remote-instances/<name>/` to the repository `.gitignore`, so the directory
  never appears in `git status`.
- To track a deployment deliberately, delete that appended line and commit the
  directory.
- On the EC2 kind, `instance-init`'s `REGION=` option selects only where the
  default AMI and availability zone are looked up; the deployment region is
  `REMOTE_AWS_REGION`, which every Terragrunt-running target requires with no
  default.
- On the azure kind, `REGION=` is refused and the deployment's placement is the
  `LOCATION=` the scaffold carries as an input; no `REMOTE_AWS_REGION` is
  demanded of azure commands.
- On the gcp kind, `REGION=` and `AMI=` are refused the same way: the placement
  is the `PROJECT=` and `ZONE=` the scaffold carries as inputs, the region
  derives from the zone, and no `REMOTE_AWS_REGION` is demanded of gcp commands.

- `make instance-deploy INSTANCE=<name>` converges the instance: terragrunt init
  (bootstrapping the EC2 instance's state bucket on the very first run, or
  ensuring the azure instance's state storage account, or ensuring the gcp
  instance's state bucket), validate, a plan guarded against accidental
  replacement, apply of exactly the guarded plan, then follow-ups.
- The follow-ups run only when a status probe reports the corresponding piece
  missing: recording the applied address (the EC2 id, or the engine-address
  record written from the terragrunt outputs on the azure and gcp kinds),
  issuing and publishing the certificate material, and pushing secrets.
- On the EC2 kind the id is recorded as soon as Terragrunt has created the
  instance, and every follow-up reads it from the id store, so a first deploy
  installs the material and pushes the secrets in the same run.
- When the material is already present, the steps are skipped entirely, so a
  deploy never restarts a live daemon; renewals are manual, via
  `make cert-status`.
- The replacement guard is the safety net worth knowing: a plan that would
  replace or destroy resources is refused unless `CONFIRM=replace` is set,
  naming the offending plan lines (see Troubleshooting).

### Why mutual TLS, and what the certificates are for

- Two independent factors stack up between this machine and the docker daemon,
  each answering a different question.
- On the EC2 kind, IAM authorizes the SSM session: the `ssm:StartSession` grant
  decides who may open the port forward at all, and removing it is the only
  revocation mechanism the platform has.
- On the azure kind, Entra authorizes the sender half the same way: the Azure
  Relay Sender role decides who may couple to the hybrid connection at all, and
  removing it, or deleting the hybrid connection itself, is that kind's
  revocation mechanism.
- On the gcp kind, IAM authorizes the tunnel the same way: the operator's Owner
  grant, or the narrow `roles/iap.tunnelResourceAccessor` role, decides who may
  open the IAP tunnel at all, and removing it is that kind's revocation
  mechanism.
- The certificates then authenticate the docker API itself, in both directions,
  on top of that forward: the daemon presents a server certificate the client
  verifies, and the client presents a certificate the daemon verifies against
  the CA it holds.
- Neither factor substitutes for the other.
- A valid SSO or Entra identity alone commands nothing, and a copied client
  certificate is inert without a forward the cloud authorizes.

- Certificate material lives per instance under `~/.docker/certs/<name>/` (or
  `$DOCKER_CONFIG/certs/<name>/`).
- The same directory holds the instance's recorded EC2 id: an `instance-id` file
  written by `make instance-link` and, automatically, by `make instance-deploy`,
  read by every remote target's resolver, so no id variable is ever set by hand,
  and an id dies with its instance.
- `make cert-status` reports client and CA expiry per instance, for the remote
  engines only: EC2 and azure both carry TLS material locally, and an ssh engine
  has none, so only an ssh engine is refused.
- A renewal is a deliberate, manual step and touches nothing on the running
  instance, because the daemon accepts any client certificate that chains to its
  CA.

### Stop, start and destroy

- `make instance-stop INSTANCE=<name>` stops the instance's VM and waits until
  its platform reports it down (EC2 `stopped`, azure `PowerState/deallocated`,
  gcp `TERMINATED`).
- `make instance-start INSTANCE=<name>` starts it again and waits for its engine
  agent to report ready (the EC2 SSM agent's `Online`, the azure VM agent's
  `Ready`, or the gcp startup script's `general-dev/provisioned` marker).
- Everything on the instance survives the cycle: containers, images, volumes,
  the cloned checkouts.
- The port forward does not survive it; open the forward again after a start
  with `make connect-refresh INSTANCE=<name>`, which reopens the tunnel and
  leaves the active docker context alone.
- If connecting then still fails, reinstall the daemon's TLS material with
  `make cert-install INSTANCE=<name>`.

- `make instance-destroy INSTANCE=<name>` runs terragrunt destroy for that
  instance, then cleans up everything Terragrunt does not know about: for an EC2
  instance its Parameter Store parameters, for a gcp instance its five Secret
  Manager secrets, and for every kind its docker context and its certificate
  directory (the recorded id file included; on the azure and gcp kinds the same
  directory carries the engine-address record).
- `ALL=1` destroys every configured instance, and only that form requires
  `CONFIRM=destroy`, because a typo'd ALL should never be all it takes to end
  the fleet.

- Each instance owns its remote-state store, and it stands outside that
  instance's lifecycle: one store per instance, named from
  `remote-instances/root.hcl`'s own template and a committed suffix.
- The EC2 kind's S3 bucket is
  `tg-state-<instance-name>-<region>-<account-id>-<suffix>`.
- The azure kind's storage account composes its lowercase-alphanumeric form from
  the same per-instance naming idea, holding a `tfstate` blob container in a
  dedicated `rg-<instance>-state` resource group.
- The gcp kind's bucket composes its `gdstate-<sanitized-instance>-<digest>`
  form from the same idea, in the project the deployment targets.
- No destroy target deletes it; two targets manage the stores instead, per kind.
- `make bucket-list` shows every store the fleet's template matches and marks
  the ones a configured instance owns.
- `make bucket-delete INSTANCE=<name>` purges and deletes one; `ALL=1` deletes
  every store in the fleet and additionally requires `CONFIRM=delete`, because
  it takes every instance's state history with it.
- The surfaces are per kind: an all-EC2 fleet answers to the aws CLI and needs
  `REMOTE_AWS_REGION`; an all-azure fleet answers to the az CLI; an all-gcp
  fleet answers to the gcloud CLI.
- A fleet mixing the kinds is refused naming them, so the per-kind forms run on
  a fleet configured for one kind at a time.

### Working with several engines at once

- Every instance's port forward is its own: each instance's docker context
  records an allocated local port, so forwards for several instances coexist
  alongside the laptop's own engine without colliding.
- That is what lets one terminal drive a profile on each engine at once.
- A profile names its engine, and every docker call a target makes for it is
  aimed at that engine, so parallel terminals can drive profiles on different
  engines concurrently without any of them switching the context the others
  share.
- `ENGINE` addresses one engine explicitly for a target that takes no profile,
  such as `make status`, instead of following the machine-wide active docker
  context. A profile target given an `ENGINE` that disagrees with the profile
  fails, and one given the profile's own engine is accepted
  ([Selecting a profile](profiles.md#selecting-a-profile)).

`ENGINE=local` names this machine's engine; any other value names an instance
under `remote-instances/`.

Both spellings below are the same command:

```sh
make status ENGINE=acme
ENGINE=acme make status
```

- Unset, a target that takes no profile follows the active context.
- Set, every docker call the target makes is aimed at the engine it names, so one
  terminal can run `make status ENGINE=local` while another runs
  `make status ENGINE=acme`.
- Each remote engine needs its forward open first:
  `make connect-start INSTANCE=<name>` opens it as a background daemon and
  returns once docker answers through it (the engine's own kind picks the
  transport, per the ssh engine path above, so an ssh engine needs no variable).
- `make connect-start` leaves the active docker context alone unless
  `make remote` asks for the switch, and `make connect-refresh` never changes it,
  so what other terminals see stays as it was;
  `make connect-start ENGINE=<name>` opens the same forward for a terminal that
  names its engine with `ENGINE`.
- The forward daemon's lifecycle has its own targets:
  `make connect-status INSTANCE=<name>` (or `ALL=1`) reports pid, port and
  whether the tunnel answers; `make connect-stop` closes one or every forward;
  `make connect-refresh` stops and reopens from the recorded command when an SSO
  session expires or a tunnel drops; `make connect-list` shows the roster.
- `make list-instances` shows the forward port each instance's context records.

- VS Code is per container by attachment, not by switching: a window attaches to
  the container it was opened against, wherever that container lives.
- Run one window per container, each opened with `make reopen PROFILE=<name>`;
  `ENGINE` changes what `make` addresses, never what an open window talks to.

- Three targets refuse under `ENGINE` with exit code 2: `make local`,
  `make disconnect` and `make remote`.
- They switch the machine-wide docker context, which is exactly what `ENGINE`
  exists to avoid: under it, every call is already aimed at the named engine and
  nothing needs switching.
- For the same reason, a run that names two different engines
  (`INSTANCE=a ENGINE=b`) is refused before any work happens.

## Agent skills

- The steps above reach a human through make; the same surface reaches an AI
  agent through the `gd-` skill roster shipped in this checkout.
- Every skill lives in one canonical place, `.agents/skills/<name>/SKILL.md`,
  prefixed `gd-` so the names are agent-agnostic.
- Every skill drives the same targets this runbook states, asking for what it
  needs, verifying each step, and refusing to guess.
- The profile steps have a family of their own: `gd-profile-create` makes the
  profile of step 6, `gd-profile-apply` carries out "Changing a container", and
  `gd-profile-doctor` diagnoses one profile without changing anything.
- The roster, its families and its coverage guarantee are
  [skills.md](skills.md).

Claude Code gets the roster from the released plugin, described in
[skills.md](skills.md)'s "Releasing the plugin" section, and can load this
checkout for one session with `claude --plugin-dir`. Nothing is wired on this
Mac, and [skills.md](skills.md)'s "Installing for agents" section says what
that means.

## Troubleshooting

- **Ruff or Python logs `spawn .venv/bin/python ENOENT`.**
  - Symptom: the container's Ruff log shows the error and falls back to its
    bundled binary.
  - Cause: a host-OS virtual environment created inside the workspace. The
    extensions resolve `.venv/bin/python` in a folder they open, and its
    symlinks point at the macOS Python.
  - The repository's Makefile already redirects uv's project environment outside
    the workspace (`UV_PROJECT_ENVIRONMENT` in the Makefile), so this only
    happens after a bare `uv run` in the repository root.
  - Fix: delete the `.venv` directory and run the work through the Makefile (for
    example `make test`) instead of a bare `uv run`.

- **An AWS credential expired.**
  - Symptom: opening a shell prints
    `notice: <NAME> expired; refresh with: make push-creds PROFILE=<name>` on
    stderr, naming the profile that was pushed, and the AWS variables are
    absent from that shell.
  - The fragment's guard exports nothing past expiry rather than exporting stale
    values.
  - Fix: re-login the host's session if it lapsed
    (`aws sso login --profile <profile>`), then run
    `make push-creds PROFILE=<name>`, or `make up PROFILE=<name>`, which pushes
    as part of its normal work, and open a new shell.

- **A keychain item is missing.**
  - Symptom: `make push-creds PROFILE=<name>` aborts with
    `cannot resolve <NAME> from the keychain source`, naming the keychain
    service and the command that failed.
  - The container is already built, so no rebuild is needed.
  - Fix: `make creds-init PROFILE=<name>` stores the item (the error message
    says so), then re-run `make push-creds PROFILE=<name>`.
  - An item that exists with an empty password counts as missing; creds-init
    stores over it, when it is under the account it stores under
    ([Host credentials](environment-files.md#host-credentials-hostcreds)).

- **The scanner blocked a commit.**
  - Symptom: pre-commit (or `make lint-secrets`) fails with a finding naming a
    hostcreds credential.
  - `make lint-secrets` compares every scanned line against the real values of
    the keychain secrets of every profile under `GD_PROFILES_DIR`, so a pasted
    fragment or an accidentally committed value is caught even when it matches
    no generic pattern.
  - The finding never prints the value.
  - Fix: remove the value from what is being committed; it already lives in the
    keychain and travels by push, so nothing needs it in git.
  - There is no ignore list and no suppression annotation: a finding is either
    real, and fixed, or a suspected false positive requiring human review.

- **The scanner could not check for a secret.**
  - Symptom: the report line of pre-commit, the push hook or
    `make lint-secrets` names `<profile>/<NAME>` after `unavailable:`. The scan
    still ran and did not fail.
  - Cause: `GD_PROFILES_DIR` is set, so the scanner compares every line against
    the value of each keychain secret of each profile under it, and the keychain
    item of that secret cannot be read or is blank, as on a second machine or
    before the keychain items are stored. A scan's availability does not depend
    on live credentials, so the secret is skipped and named, and a line that
    holds its value would not be caught.
  - Fix: `make creds-init PROFILE=<name>` stores the missing item, so the next
    scan compares against it.

- **A deploy refuses with "this plan replaces or destroys resources".**
  - Symptom: `make instance-deploy INSTANCE=<name>` stops before applying and
    prints the offending plan lines (`must be replaced`, or a `Plan:` line
    counting resources to destroy).
  - Cause: an edit to the per-instance file forces Terraform to replace a
    resource that exists. On the azure kind, a change to
    `provider/azure/modules/compute/gd-relay-listener.py` or to the cloud-init
    that embeds it changes the virtual machine's `custom_data`, which Azure
    cannot update in place, so the next `make instance-deploy` replaces the
    instance and needs `CONFIRM=replace` (see
    [provider/azure/README.md](../provider/azure/README.md)).
  - What dies if you proceed: the instance the plan replaces. On the EC2 kind
    that is the current instance and its volumes, and with them every container
    on that engine and the cloned checkout in its volume; unpushed work goes
    with it. On the azure kind it is the virtual machine and its root disk; the
    data disk that holds the workspace volume and the daemon's images and
    containers (`create_data_volume`, on by default) is a separate resource, so
    it is lost only if the plan lists it.
  - Deploy converges the fresh instance it creates, but it cannot bring data
    back.
  - Fix: push anything worth keeping from the container first (`make exec
    PROFILE=<name>`, for each profile on the instance), then re-run deliberately
    with
    `make instance-deploy INSTANCE=<name> CONFIRM=replace`.
  - A plan that only changes resources in place never reaches this guard.

- **`make instance-destroy ALL=1` refuses.**
  - Symptom: the target stops and prints this message.
  - Message: "ALL=1 destroys every configured instance; confirm it".
  - Cause: the fleet-wide form destroys every instance under `remote-instances/`
    and demands an explicit confirmation for exactly that reason.
  - Fix: if a fleet teardown is meant,
    `make instance-destroy ALL=1 CONFIRM=destroy`; to end one instance,
    `make instance-destroy INSTANCE=<name>`, which needs no confirmation.

- **A remote target reports the engine unreachable, or no recorded id.**
  - Symptom: `make verify-container PROFILE=<name>` reports the engine
    unreachable, and `make connect-start` or any docker call against the remote
    context fails with a connection diagnosis, or names a missing recorded id. A
    forward left idle ends with the message "session timed out due to
    inactivity".
  - Cause: the SSM port forward is not open. An SSM session ends after its idle
    timeout, so a forward nothing uses does not stay open; it also ends when the
    laptop sleeps or when the SSO session lapses. The instance is not at fault.
  - The idle timeout is a Session Manager preference of the AWS account, and AWS
    documents its default and range in
    [Specify an idle session timeout value](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-preferences-timeout.html).
  - Fix: reopen the forward for that instance with
    `make connect-refresh INSTANCE=<name>` (after
    `aws sso login --profile <profile>` if the session expired), which leaves
    the active docker context alone, then retry.
  - If the failure instead names a missing recorded id, record it with
    `make instance-link INSTANCE=<name> INSTANCE_ID=<id>`, or re-run
    `make instance-deploy INSTANCE=<name>`, which records the id automatically.
  - `make list-instances` shows the forward port each instance's context
    records.

- **An azure connect fails with 401.**
  - Symptom: `make connect-start INSTANCE=<name>` against an azure engine prints
    an authorization refusal naming the relay and a 401.
  - Cause: the Entra token the sender presents has expired; it lives roughly an
    hour.
  - Fix: `az login`, then `make connect-refresh INSTANCE=<name>`, which re-opens
    the forward from its recorded command with a fresh token.

- **The azure relay answers 404, no listener.**
  - Symptom: a connect or a docker call against an azure engine fails naming the
    hybrid connection and 404.
  - Cause: the VM-side listener is not running. It stops itself after an idle
    stretch, because azure bills listener-hours while a connected listener
    exists.
  - Fix: `make connect-refresh INSTANCE=<name>` re-runs the recorded daemon
    command, and that command starts the listener first (through one
    `az vm run-command invoke`), so run it rather than retrying whatever call
    surfaced the 404.
  - `make connect-start INSTANCE=<name>` starts the unit the same way when no
    forward is open, and leaves a forward that is already open alone, which is
    the usual state when a 404 surfaces in the middle of a session.

- **The azure listener refuses to start.**
  - Symptom: the run-command that `make connect-start` issues returns and the
    unit still reports inactive.
  - Cause: something on the VM side (a stale unit, a package, an identity role)
    is keeping it down.
  - Fix: read why the unit is not active with the same channel the start used:
    `az vm run-command invoke -g <resource-group> --vm-name <vm-name>
    --command-id RunShellScript --scripts "journalctl -u gd-relay -n 50
    --no-pager"`, then take the action its output names.
  - The resource group and VM name are in the instance's address record.

- **The azure VM is deallocated.**
  - Symptom: every azure probe dashes, or a connect names the VM stopped.
  - Cause: the instance was deallocated, deliberately with `make instance-stop`
    or by an idle policy on the subscription.
  - Fix: `make instance-start INSTANCE=<name>` starts the VM and waits until its
    agent reports ready, then `make connect-refresh INSTANCE=<name>` re-opens
    the forward.

- **The deploy dies in `SubscriptionNotFound` on a storage create.**
  - Symptom: `instance-deploy` fails while bootstrapping the state store, and
    the raw output is `(SubscriptionNotFound) Subscription <id> was not found.`
  - Cause: a fresh subscription has the resource providers unregistered, and
    azure's error for it surfaces here first.
  - Fix: register them, then re-run the deploy; the command block is in
    [azure-requirements.md](azure-requirements.md), section 2's
    once-per-subscription note.

- **The apply dies in a VM quota or SKU error.**
  - Symptom: `terragrunt apply` fails with
    `exceeding approved <family> Cores quota` (the subscription has a zero-core
    limit for that VM family) or `SkuNotAvailable` (the family has quota but the
    region has no capacity).
  - Cause: azure rations VM families per region, and a fresh subscription starts
    at zero for most of them.
  - Fix: pick a size whose family shows nonzero quota and no restriction (the
    check commands are in [azure-requirements.md](azure-requirements.md),
    section 2), then set `vm_size` (and `os_image_urn` for an x64 size) in the
    scaffolded `terragrunt.hcl` and re-run
    `make instance-deploy INSTANCE=<name>`.

- **A deploy fails with `Error acquiring the state lock`.**
  - Cause: a previous deploy was killed mid-plan and its Terragrunt state lock
    survived.
  - Fix: the failed plan's printed output names the lock id; run
    `cd remote-instances/<name> && terragrunt force-unlock <lock-id>` with it,
    then re-run the deploy.
