# Profiles

A profile is one JSON file, `profiles/<name>/profile.json` in the profiles
repository, that says what one container is built with: where it runs, the
GitHub accounts it commits as, the names of its secrets, the AWS profiles it can
use and the provider Claude Code calls. A profile holds names only,
never a value: it names a secret and says where its value is kept.
[ADR 0003](adr/0003-profiles.md) records why profiles exist and what they
decide, and [ADR 0004](adr/0004-bundles-and-tool-ref.md) why a profile chooses
its bundles and pins its tool ref.

The `gd_kit.profile` package reads a profile into a typed, frozen `Profile`,
refuses a file that breaks the schema with one error that lists every problem,
and turns a valid profile into the text of the files a container needs. It reads
and writes no file except the profile itself. Writing the rendered text into a
container is the job of whatever calls it.

## Example profile

This profile is valid once each placeholder is replaced with twelve digits. The
account numbers are placeholders, `<account-id-dev>` and `<account-id-prod>`,
because the secret scan this repository runs on every commit refuses a
twelve-digit number in a tracked file. A real profile holds the twelve digits.

```json
{
  "schema": 1,
  "engine": "local",
  "github": {
    "accounts": {
      "personal-user": {
        "name": "Personal User",
        "email": "personal-user@example.com"
      },
      "work-user": {
        "name": "Work User",
        "email": "work-user@example.com"
      }
    },
    "default": "personal-user",
    "orgs": {
      "example-org": "work-user"
    },
    "gh": true
  },
  "secrets": {
    "EXAMPLE_API_TOKEN": {
      "source": "keychain"
    },
    "ZAI_API_KEY": {
      "source": "keychain",
      "service": "example-service",
      "account": "personal-user"
    }
  },
  "aws": {
    "profiles": {
      "example-dev": {
        "sso_start_url": "https://example-sso.identitycenter.example.com/start",
        "sso_region": "us-east-1",
        "account_id": "<account-id-dev>",
        "account_name": "Example Development Account",
        "role_name": "ExamplePermissionSet",
        "region": "us-west-2"
      },
      "example-prod": {
        "sso_start_url": "https://example-sso.identitycenter.example.com/start",
        "sso_region": "us-east-1",
        "account_id": "<account-id-prod>",
        "account_name": "Example Production Account",
        "role_name": "ExamplePermissionSet",
        "region": "eu-central-1"
      }
    },
    "output": "json",
    "export": ["example-dev"]
  },
  "claude": {
    "provider": "anthropic-oauth"
  }
}
```

A profile for a container on a remote instance that calls Claude through Bedrock
is smaller, since it needs no organization route, no secret and no second AWS
profile.

```json
{
  "schema": 1,
  "engine": {
    "instance": "remote-one"
  },
  "github": {
    "accounts": {
      "personal-user": {
        "name": "Personal User",
        "email": "personal-user@example.com"
      }
    },
    "default": "personal-user",
    "orgs": {},
    "gh": false
  },
  "secrets": {},
  "aws": {
    "profiles": {
      "example-dev": {
        "sso_start_url": "https://example-sso.identitycenter.example.com/start",
        "sso_region": "us-east-1",
        "account_id": "<account-id-dev>",
        "account_name": "Example Development Account",
        "role_name": "ExamplePermissionSet",
        "region": "us-west-2"
      }
    },
    "output": "json",
    "export": ["example-dev"]
  },
  "claude": {
    "provider": "bedrock",
    "bedrock": {
      "aws_profile": "example-dev",
      "region": "us-east-1"
    }
  }
}
```

## Schema reference

This page is the one place the schema is written down. The schema version is
`1`, every key in the lists below is required unless its entry says otherwise,
no key has a default except that a profile without `bundles` gets the default
bundles, and a key the schema does not know is a problem wherever it sits. A key
written twice in one object is a problem too, because JSON parsers keep the last
one and say nothing.

A document nested more than 32 levels deep, counting each object and list that
holds another, is refused with the one problem `not a usable profile: the
document is nested too deeply, more than 32 levels`, before any other rule is
checked. The line names nothing of what the document holds. A valid profile is
four levels deep at most: the document, a section, a group whose entries the
author names, and one entry, as in `github.accounts.<user>.name`. The limit is
`gd_kit.nesting.MAX_NESTING_DEPTH`, the same on every Python, and not whatever
depth the interpreter's JSON parser happens to read.

The profile's name is the name of the folder that holds `profile.json`, the
`<name>` in `profiles/<name>/profile.json`. It follows the name grammar of
`gd_kit.semver`, `[a-z0-9]+(-[a-z0-9]+)*`, and `repo` is reserved for changes
that belong to no profile. A name that ends in `-claude` is refused as well:
the Claude state volume of the profile `a` is `general-dev-a-claude`, which is
also the workspace volume of a profile `a-claude`, and one volume cannot be
both.

- `schema`: The integer `1`, the version this tool reads. A number above `1`
  is a profile for a newer tool, and is refused as `schema: is newer than the 1
  this tool reads; update this checkout, or pin the profile's gd-kit to a
  release that reads it`. Any other value is refused as `schema: must be the
  integer 1, the version this tool reads`.
- `engine`: `"local"`, or an object with `instance`, the name of a remote
  instance.
- `github`: The accounts and how they are used, below.
- `secrets`: The names of the credentials the container receives, below.
- `aws`: The AWS profiles written into the container, below.
- `claude`: The provider Claude Code calls, below.
- Removed: the `opencode` section, which configured an agent the container no
  longer installs. A profile that still has it is refused, with the other
  problems of the file, as `profile: the key 'opencode' was removed, because the
  container no longer installs opencode; delete the 'opencode' section from the
  profile`. To migrate, delete the `opencode` section. [ADR
  0005](adr/0005-remove-opencode.md) records the removal.
- `bundles`: Optional. The bundles installed on top of the core, below. A
  profile that leaves it out gets the default bundles.
- `tool_ref`: Optional. The git ref the container's tooling comes from, below. A
  profile that leaves it out uses the checkout it is run from.

`engine.instance` follows the same name grammar as a profile name, with no
reserved word.

The two optional keys are additive, so the schema version stays `1`: a profile
that holds neither is the profile it was before they existed. A release of this
tool from before they were added refuses a profile that holds either, as an
unknown key, so a profiles repository moves its pin of gd-kit to a release that
reads them before it adds one.

### `github`

- `accounts`: An object from a GitHub user name to an object with `name`, the
  display name commits carry, and `email`. At least one account is required.
- `default`: The user name of an account in `accounts`: the identity a
  repository gets when no organization rule applies.
- `orgs`: An object from a GitHub organization name to the user name of the
  account that reaches it. It may be empty.
- `gh`: `true` when `gh` is signed in as every account, `false` when it is not
  signed in.

A user name is letters and digits with single hyphens between them, and an
enterprise managed user may end in an underscore and a code; the whole name,
code included, is at most 39 characters. An organization name is the same
without the underscore. Two names that differ only by case are one name to
GitHub, so they are refused. A display name is one printable line with no space
at either end, and an email is a plausible address.

### `secrets`

Each key is the name of a credential and each value is an object with `source`,
which is always `keychain`, and the optional `service` and `account` labels that
say which keychain item holds the value. A label is a non-empty string of
printable characters with no quote.

A name follows the [credential name
rules](environment-files.md#credential-names-and-keychain-items): its grammar,
because the name becomes a shell variable and a file name, and the reserved
names it lists, because a credential with one would shadow something else at
shell startup. A profile refuses two more, `GH_TOKEN` and `GITHUB_TOKEN`, as
that page says. The same page says which keychain item each secret is read from.

### `aws`

- `profiles`: An object from a profile name to an object with `sso_start_url`,
  `sso_region`, `account_id`, `account_name`, `role_name` and `region`, all
  required. It may be empty.
- `output`: The CLI output format: `json`, `yaml`, `yaml-stream`, `text` or
  `table`. Required when `profiles` is not empty, and optional otherwise.
- `export`: A list of at most one profile name on the Mac whose session is
  exported into the container. Every exported session sets [the same three AWS
  variables](environment-files.md#credential-names-and-keychain-items), so a
  second profile would replace the first. It may be empty and need not name a
  profile this one defines.

`sso_start_url` is an `https` URL with a host. `sso_region` and `region` are AWS
region names such as `us-east-1`. `account_id` is exactly twelve digits,
`account_name` is one printable line and `role_name` is an IAM role name of at
most 64 characters. A profile name starts with a letter or digit and holds only
letters, digits, dots, underscores and hyphens.

### `claude`

- `provider`: One of `anthropic-oauth`, `anthropic-api-key`, `bedrock`, `zai` or
  `openrouter`.
- `bedrock`: Required for the `bedrock` provider and refused for every other
  one: an object with `aws_profile`, a name in `aws.export`, and `region`.

### `bundles`

A container always has the core: the features `python`, `node`, `common-utils`,
`github-cli`, `docker-in-docker`, `claude-code`, `uv` and `apt-packages`. A
bundle is a named set of related tools together with the VS Code extensions and
settings that exist only because of them, and `bundles` is the list of the
bundles the container gets on top of the core, each at most once:

- `aws`: The AWS CLI, the Session Manager plugin and `aws-sso-util`, as `aws`,
  `session-manager-plugin` and `aws-sso-util`.
- `azure`: The Azure CLI, `az`.
- `gcp`: The Google Cloud CLI, `gcloud`.
- `google-workspace`: The Google Workspace CLI, `gws`.
- `k8s`: `kubectl` and `helm`.
- `node`: TypeScript and ESLint, as `tsc` and `eslint`.
- `python`: Ruff, mypy, pytest, bandit, pipenv and virtualenv, as `ruff`,
  `mypy`, `pytest`, `bandit`, `pipenv` and `virtualenv`.
- `terraform`: `terraform`, `terragrunt` and `tflint`.

The core holds the Python and Node runtimes, and the `python` and `node` bundles
hold the tools around them, so listing either name asks for the bundle and is
never refused as a core name.

What a bundle file holds, and how a build merges its tools, extensions and
settings into the core, is in [the container
definition](devcontainer.md#definition).

A profile that leaves `bundles` out gets `aws`, `azure`, `k8s` and `terraform`,
the four bundles that release `devcontainer--v1.0.0` installed in every
container. That release and 1.0.1 installed more in every container: `gcloud`,
and the Python tools `flake8`, `black`, `yapf`, `mypy`, `pydocstyle`,
`pycodestyle`, `bandit`, `pipenv`, `virtualenv`, `pytest` and `pylint`, besides
`aws-sso-util`. `gcloud` is in the `gcp` bundle. The `python` bundle holds
`mypy`, `pytest`, `bandit`, `pipenv` and `virtualenv` and adds `ruff`, which
replaces `black`, `flake8`, `yapf`, `pydocstyle`, `pycodestyle` and `pylint`, so
no bundle holds those six. A profile that leaves `bundles` out installs no
Python formatter: the Python feature sets autopep8 as the formatter of Python
files, the core excludes that extension, and Ruff comes with the `python`
bundle. `gcp`, `google-workspace`, `node` and `python` are
installed only when the profile lists them, so a profile that leaves `bundles`
out has no `gcloud`, none of the tools of the `python` bundle, no TypeScript and
no ESLint until it lists `gcp`, `python` and `node`. The versions are the latest
([Versions](devcontainer.md#versions)). `"bundles": []` is the core only. A list
gets exactly the bundles it names on top of the core, kept in alphabetical order
whatever order the file gives, so listing `terraform` before `aws` is the same
profile as listing `aws` first.

A name that is no bundle, a name listed twice and the name of a core feature
that is no bundle are each a problem, and a list with a problem is refused and
never read as the default.

### `tool_ref`

`tool_ref` is a git ref name as plain text, and it names one of three things on
origin. A profile that leaves it out uses the checkout it is run from.

- A release tag, `devcontainer--v<major>.<minor>.<patch>`, with no leading zero,
  such as `devcontainer--v2.0.0`. It is the pinned form, and the only kind that
  is built without `DEV=1`.
- A branch. A branch moves, so a build of one is refused without `DEV=1`.
- A commit, written as the 40 or 64 lower-case hexadecimal digits of its id. A
  commit names no release, so a build of one is refused without `DEV=1`, and
  origin must hold a branch or a tag that reaches it. A short id or one with an
  upper-case digit is read as a name, and when origin holds no tag or branch of
  that name the build says a commit is given as 40 or 64 lower-case hexadecimal
  digits.

A tag of any other name, such as `devcontainer--v1.2.3-rc1`, is not a release
either, and is built only with `DEV=1`.

```json
{
  "bundles": ["aws", "node", "terraform"],
  "tool_ref": "devcontainer--v2.0.0"
}
```

The schema checks the shape of the text and nothing else, so a profile is
checked with no network, and `make profile-check PROFILE_FILE=<path>` and
`make profile-validate PROFILE=<name>` pass a profile whose `tool_ref` is a
branch or a commit that `make build PROFILE=<name>` then refuses. The text is at
most 200 characters of letters, digits, `.`, `_`, `-`
and `/`, starts with a letter or digit, and has no `..`, no `//`, no trailing
`/` or `.`, no part between slashes that starts with `.`, and no part that ends
with `.lock`. Whether the ref exists on origin, whether it is a tag, a branch or
a commit, whether `DEV=1` is needed, and whether it is no older than
`devcontainer--v1.0.0`, the first release that reads a profile, needs origin and
is not a schema rule. `gd_kit.profile.model.SCHEMA_FIRST_RELEASE` holds that
release for each schema version. [A pinned
`tool_ref`](devcontainer.md#a-pinned-tool_ref) says how `DEV=1` is given and
what a pinned build needs.

A build clones origin at the ref ([a pinned
`tool_ref`](devcontainer.md#a-pinned-tool_ref) says how a build clones it), so
the workspace of the container is a clone with `HEAD` detached and never on a
branch. The [unpushed-work
guard](devcontainer.md#guarding-unpushed-work) counts a detached commit as
pushed when a branch of the clone holds it, and the clone holds every branch of
origin. A release tag on a commit that a branch of origin contains is therefore
not unpushed work. A tag that no branch of origin contains is: the guard reports
the detached `HEAD`, `make check PROFILE=<name>` fails, and
`make clean PROFILE=<name>` and `make rebuild PROFILE=<name>` refuse until
`FORCE=1` is given. A commit pinned with `DEV=1` is read the same way.
`tests/test_workspace_guard_pinned_clone.py` runs the guard over a clone at a
tag a branch holds and over one at a tag none holds, each made with the
steps the seed prints.

## Cross-field rules

A field that depends on another is checked against it, and a problem in the
field it depends on does not hide a problem in this one.

- `github.default` and every account in `github.orgs` must be a key of
  `github.accounts`.
- A provider that reads a key needs its secret in `secrets`: `anthropic-api-key`
  needs `ANTHROPIC_API_KEY`, `zai` needs `ZAI_API_KEY` and `openrouter` needs
  `OPENROUTER_API_KEY`. `anthropic-oauth` signs in interactively and `bedrock`
  reads an AWS profile, so neither needs a secret.
- `claude.bedrock.aws_profile` must be one of `aws.export`, since it is the
  Mac's session that Claude signs in with.
- `aws.output` is required exactly when `aws.profiles` is not empty.
- `bundles` and `tool_ref` are each checked on their own and against no other
  key. A rule that needs more than the file, such as whether a ref is on origin,
  is not a rule of this page.
- Two rules need the build and not the file, and a build that breaks one stops
  before it makes anything and says how to fix it.
  [ADR 0004](adr/0004-bundles-and-tool-ref.md) records why for both.
  - A container on an EC2 engine needs the `aws` bundle, so a profile on one
    that leaves it out is refused, and `aws` is never added for it.
  - A config with no `bundles` folder predates bundles, as the config of a
    `tool_ref` older than release 2.0.0 does, and its `devcontainer.json` holds
    every feature. Its container is therefore built with the four bundles
    release 1.0.0 installed, so a profile on it lists exactly those four or
    leaves `bundles` out, and any other selection is refused with a message that
    names the four. That layout installs more than the four, whatever is
    selected: `gcloud` and the Python tools that [the default leaves
    out](#bundles) are in every container of it. A build records the layout as
    `DEVCONTAINER_LAYOUT=legacy`, so that [the verification](#verifying) does
    not fail the container for them. The absent folder is the only sign of that
    layout, so a build also refuses such a config whose `devcontainer.json`
    lacks a feature that the four bundle files of this checkout install,
    comparing the ids without their version tags, and names the ids it lacks.

When a section is the wrong kind, such as a list where an object belongs, it is
reported once and the checks that depend on it are skipped, so one mistake is
not reported as several.

## What the renderers write

Each renderer is a pure function of the profile: it reads nothing, writes
nothing, and gives the same bytes on every run. The git and AWS renderers write
each name and value onto a line, so they raise `RenderError`, naming the field
and not repeating the value, when one is not the form the loader requires, such
as a name that holds a quote, a slash or a newline, or any character that does
not print, which `load_profile` never lets through but a `Profile` built by hand
can hold. The files below are what the examples above render to, and the tab
that indents a line of a git config file is shown as four spaces. `load_profile`
reads a file and `parse_profile` takes a document that is already parsed, and
both return the same `Profile`.

### `~/.config/git/config`

`render_credential_config` writes the `store` helper and a `username` rule for
the host and for each organization, in organization-name order. Git uses the
rule to pick the stored credential of the account that reaches the organization.

```ini
[credential]
    helper = store
[credential "https://github.com"]
    username = personal-user
[credential "https://github.com/example-org"]
    username = work-user
```

### `~/.config/git/profile-identity`

`render_identity` returns this file and one identity file for each account an
organization routes to, keyed by path relative to the home folder. It holds the
default account's identity and two `includeIf` blocks for each organization, one
for the `https` form of a remote and one for the `ssh` form, because
`hasconfig:remote.*.url:` matches the URL as written. A name with a `#`, `;`,
quote or backslash is quoted so git reads it back unchanged.

```ini
[user]
    name = Personal User
    email = personal-user@example.com
[includeIf "hasconfig:remote.*.url:https://github.com/example-org/**"]
    path = ~/.config/git/identity-work-user
[includeIf "hasconfig:remote.*.url:git@github.com:example-org/**"]
    path = ~/.config/git/identity-work-user
```

### `~/.config/git/identity-<account>`

One file for each account an organization routes to, holding that account's
identity.

```ini
[user]
    name = Work User
    email = work-user@example.com
```

### The include stanza in `~/.gitconfig`

Git reads `~/.gitconfig` after `~/.config/git/config` and keeps the last value
it reads, so the profile identity beats the `user` settings of `~/.gitconfig`
only when its include is the last thing in that file. `IDENTITY_STANZA` is that
include, between two marker lines, and `ensure_identity_include` returns the
text of `~/.gitconfig` with the stanza exactly once at the end and every other
line unchanged. A second call changes nothing, and a stanza with a missing,
nested or repeated marker raises `GitConfigError` rather than guessing what to
delete.

```ini
# BEGIN profile identity (managed, keep last)
[include]
    path = ~/.config/git/profile-identity
# END profile identity
```

### `~/.aws/config`

`render_aws_config` is the one writer of `~/.aws/config`, and postCreate does
not write it. Each profile is a block followed by a blank line, in the order the
profile declares them, and a profile with no AWS profiles renders an empty
string.

```ini
[profile example-dev]
sso_start_url = https://example-sso.identitycenter.example.com/start
sso_region = us-east-1
sso_account_name = Example Development Account
sso_account_id = <account-id-dev>
sso_role_name = ExamplePermissionSet
region = us-west-2
output = json
sso_auto_populated = true

[profile example-prod]
sso_start_url = https://example-sso.identitycenter.example.com/start
sso_region = us-east-1
sso_account_name = Example Production Account
sso_account_id = <account-id-prod>
sso_role_name = ExamplePermissionSet
region = eu-central-1
output = json
sso_auto_populated = true

```

### Claude managed settings

`render_claude_settings(profile, template)` returns a copy of the provider's
template, the settings the caller loaded for `claude.provider`, for
`/etc/claude-code/managed-settings.json`. For the `bedrock` provider it also
sets three variables in the template's `env` from `claude.bedrock`:
`CLAUDE_CODE_USE_BEDROCK` is `"1"`, `AWS_PROFILE` is `aws_profile` and
`AWS_REGION` is `region`. It raises `RenderError` when the template is not an
object, when its `env` is not an object, when it is nested more deeply than a
profile may be ([the limit](#schema-reference)), or when the template already
sets one of those three variables, since the profile owns them.

### Provider variables of an older config root

A profile no longer chooses `ZAI_ENABLED` or `OPENROUTER_ENABLED`, and a build
sets neither, with one exception. A build of a config root that holds
`opencode.json` sets both to `0` in the container's environment, only when that
file exists, and a config root without it gets neither variable. A pinned
[`tool_ref`](#tool_ref) from before the removal is such a root, and its
container refused to provision unless both variables were set. [ADR
0005](adr/0005-remove-opencode.md) records why.

## Desired state and difference

`desired_state(profile)` reduces a profile to a `State` of names, with one flag
that only a container sets: the secret names, the exported AWS profile names,
the accounts `gh` and git are signed in as, the account each scope commits as,
the Claude provider, the bundles, the ref the container is built with and the
paths of the files a push manages. A `State` holds no secret, no email address
and no URL, and a report built from one prints names only: the ref is compared,
and a line says `tool ref` and never the ref.

- `gh_accounts` is every account when `github.gh` is true and none otherwise.
- `git_accounts` is the default account and every account an organization routes
  to.
- `identity` maps a scope to the account it commits as: each organization by
  name, and the default under `(default)`, which GitHub does not allow as an
  organization name, so no organization can collide with it.
- `bundles` is the set of bundles the profile resolves to: [the
  default](#bundles) when the key is left out, and the empty set for `[]`. The
  state of a container has a third value, which is no set at all: a container
  built before the build recorded its bundles has no record, and its `bundles`
  is unknown.
- `tool` is `ref` mapped to the profile's `tool_ref`, and empty when the profile
  has none.
- `files` always holds `/etc/claude-code/managed-settings.json`,
  `.git-credentials`, `.config/git/config` and `.config/git/profile-identity`,
  one `.config/git/identity-<account>` for each routed account,
  `.config/gh/hosts.yml` when `github.gh` is true and `.aws/config` when
  `aws.profiles` is not empty.
- `legacy_layout` is a boolean and no name: true for a container whose
  environment records `DEVCONTAINER_LAYOUT=legacy`, an image built from a config
  from before bundles ([the rule](#cross-field-rules)). A profile cannot be of
  that layout, so the desired state holds false and `diff` does not compare it.
  The probe under [Verifying](#verifying) reads it.

`diff(desired, actual)` compares two states, the second collected from a
container by the caller, and returns the `Entry` values a push would add, change
and remove. An `Entry` is a section and a name and nothing else. A name only the
desired state holds is added, a name only the actual state holds is removed, and
a name both hold with a different account, provider or ref is changed. A
container that records no bundles is the one changed entry `(not recorded)`: no
bundle is added or removed, since nothing says which the container holds. The
entries are sorted, and `is_empty` is true when the container already matches.

## Pushing a profile

`push` in `devcontainer_config.profile_push` makes a container hold what a
profile declares, and `verify` in `devcontainer_config.profile_verify` checks
that it does without writing anything. Both reach the container through one
injected runner, which in production is `docker exec -i`, and both name each
item and never a value.

A push has four steps, and nothing in the container changes before the fourth.

1. It observes the container. `collect` runs one script in the container, sent
   on standard input, and returns a `State` of names, so what it reads out of a
   credential file is a user name and never a password. It reads a line of
   `~/.git-credentials` for `github.com` and no other host, so a line for
   another host shows nowhere, `profile-diff` does not list it, and a push
   removes it ([what a push writes](#what-a-push-writes)). A user part that is
   not a GitHub user name, which a pasted token can be, is read as
   `(unrecognized)`, whatever it holds. A user part of 39 characters or fewer
   that fits the user name grammar prints as a name, and a GitHub token is 40
   characters or more.
2. It plans. `plan` is a pure function of the profile and that `State`. It lists
   what to write and where each value comes from, what to remove, and which
   bundles and ref differ. It holds no value, so it can be printed.
3. It resolves every value: each secret from the keychain, each account from
   `git credential fill` and `gh auth token` on the Mac, and each file it
   rewrites from the container. A value the Mac cannot give stops the push
   here, naming the item.
4. It runs the steps in order and stops at the first that fails, then checks
   everything it wrote with the file and sign-in checks that `verify` runs. The
   probe of the bundles is `verify`'s alone, since a push cannot install a tool
   and so cannot answer for one.

A value travels on standard input and never on a command line. A failed step
names its item and quotes the first line of the error, except for a step that
carries a secret, whose error is not quoted at all, because a tool may echo
what it was given. That is the write of a credential fragment, of
`~/.git-credentials` and of the `gh` sign-in, and each reads
`<item> failed (exit N)` with no cause. A root-owned `~/.hostcreds`, a full
disk and a stopped container read the same, so look in the container with
`make exec PROFILE=<name>`.

### What a push writes

Every file is written through a temporary file that is renamed into place, under
an umask that the push sets, so a reader never sees half a file and the umask of
the `exec` that runs it widens no mode. Modes are 600 unless the list says
otherwise.

- Each secret is `~/.hostcreds/<NAME>.env` and each exported AWS session is
  `~/.hostcreds/aws-export-<profile>.env`, which carries the expiry guard. The
  directory is mode 700.
- `~/.git-credentials` has one line for each account, the default first, and
  each account is asked of the Mac's credential helper by name, so the helper
  never chooses one and the Mac's own `credential.*` settings are never read.
  The file is written whole from the profile's accounts, so a credential line
  for another host that the file holds in the container is removed by a push,
  and `profile-diff` does not list that removal, since it reads `github.com`
  lines only.
- `~/.config/git/config`, `~/.config/git/profile-identity` and each
  `~/.config/git/identity-<account>` are what `render_credential_config` and
  `render_identity` return.
- `~/.gitconfig` is read, passed through `ensure_identity_include` and written
  back at mode 644, so the include is the last thing in it and the rest is
  untouched. A damaged stanza stops the push before anything is written.
- When `github.gh` is true, `gh auth login --with-token --insecure-storage`
  signs in as each account, the default last so that it is the active one, and
  `~/.config/gh/hosts.yml` is set to 600 whatever mode `gh` gave it. An account
  the profile no longer declares is signed out of the container before any file
  is written ([signing an account out](#signing-an-account-out)).
- `~/.aws/config` is what `render_aws_config` returns, when the profile has AWS
  profiles.
- `/etc/claude-code/managed-settings.json` is mode 644 in a directory of mode
  755, written as root. It is the template of the profile's own provider
  rendered by `render_claude_settings`.

What the container holds and the profile does not declare is removed: the
fragment of a secret or an AWS session that is no longer listed, the identity
file of an account that is no longer routed to, `hosts.yml` when `github.gh` is
false, and `~/.aws/config` when there are no AWS profiles. The git credentials
and the git config are rewritten whole, so an account that is dropped leaves
them with no trace.

### Signing an account out

An account that a profile no longer declares is signed out of `gh` in the
container with this command, where `<account>` is its user name:

```text
gh auth logout --no-revoke --hostname github.com --user <account>
```

The sign-out is local to the container: the account's token is not revoked on
GitHub. The token in the container is a copy of the one `gh` holds on this
machine for the account, so a revocation would end this machine's own sign-in
too. The push runs `gh` on this machine only to read a token, so this machine's
sign-in stays as it was.

`gh auth logout` also removes git's saved HTTPS credentials for the host. That
is why the sign-outs run before any file is written: `~/.git-credentials` is
written after the last one, so the file a push that drops an account ends with
is the file the push wrote, and no second push is needed.

The container needs a `gh` whose `gh auth logout` has `--no-revoke`, which `gh`
2.106.1 and 2.108.0 have. The image installs the latest `gh` when it is built,
so an image built before the flag existed lacks it. A push that drops an
account then stops at the first sign-out, before it has written anything, and
says so in the error of the step, since a sign-out carries no secret and the
first line of its error is quoted:

```text
gh sign-out <account> failed (exit 1): unknown flag: --no-revoke
```

`make rebuild-no-cache PROFILE=<name>` builds the image again with the latest
`gh`.

### Provider templates

Each provider has one template in `.devcontainer/claude-providers/`, named
`<provider>.json`, for `anthropic-oauth`, `anthropic-api-key`, `bedrock`, `zai`
and `openrouter`. A profile adds to a template and never rewrites it, so the
`bedrock` template sets none of the three variables the profile owns. A push
stops, naming the path, when the template of the profile's provider is missing,
is not JSON or is not a JSON object.

The provider a container holds is found by comparing the managed settings,
byte for byte, with the render for the profile's own provider. A file that
differs is a changed provider, and no stamp is kept beside it.

### Entries that need a rebuild

The bundles and the ref are what a container's environment records of how it
was built. The build writes `DEVCONTAINER_BUNDLES` and `DEVCONTAINER_TOOL_REF`,
`gd_kit.profile.bundles` spells the two names once, and the collector reads them
back with `printenv`. A push cannot change an environment variable, so it reads
each entry, reports one that differs as needing a rebuild, and writes nothing
for it. One function, `rebuild_entries` in `devcontainer_config.profile_push`,
picks those entries, and `profile-diff`, `push-creds` and `verify-container` all
use it. A third variable, `DEVCONTAINER_LAYOUT`, is written only for a config
from before bundles ([the rule](#cross-field-rules)). It is no entry and is
compared with nothing: it says what the image holds, which the probe under
[Verifying](#verifying) reads.

- A bundle the profile selects and the container was not built with is added
  (`+ bundles <name>`), and one the container was built with and the profile no
  longer selects is removed (`- bundles <name>`).
- A ref that differs, or that only one side has, is `tool ref`. It is compared
  and never printed. An unset `DEVCONTAINER_TOOL_REF` and an empty one both mean
  no ref, since a release before 2.0.0 had no `tool_ref` and pinned nothing.

Each line of `profile-diff` names the profile in the command that fixes it:

```text
+ bundles terraform (needs a rebuild: make rebuild PROFILE=<name>)
- bundles azure (needs a rebuild: make rebuild PROFILE=<name>)
~ tool ref (needs a rebuild: make rebuild PROFILE=<name>)
```

`make push-creds PROFILE=<name>` prints one line for each such entry after what
it wrote, such as `bundles azure: differs from the container's environment,
which only a rebuild changes`. A bundle name in the container's record that this
checkout does not know is read as `(unrecognized)`, since the record is read out
of the container like every name.

A push ends with one line that says which of two things is true, and exits 0
for both. When no entry waits for a rebuild it is `the profile is in the
container`. When some do, it is `the profile's files and credentials are in the
container, and the entries listed above wait for a rebuild: make rebuild
PROFILE=<name>`, so the last line of a push is never a claim that the profile
is in the container while an entry above it says it is not.

The bundles are read in three states, which are different facts:

- A set: `DEVCONTAINER_BUNDLES` lists them, such as `aws,terraform`.
- None: the variable is there and empty. A profile with `"bundles": []` matches
  it, and a profile that selects a bundle adds each one it selects.
- Not recorded: the variable is not there, which is how a container built before
  bundles were recorded is, any release before 2.0.0 (`devcontainer--v1.0.0` and
  `devcontainer--v1.0.1`). It is not read as the bundles those releases
  installed or as any other set, since the absence of a record says nothing of
  what the container holds.

For the last, `profile-diff` prints one line and says a rebuild records the
bundles: `~ bundles (not recorded) (needs a rebuild: make rebuild
PROFILE=<name>, which records it)`. `verify-container` fails it the same way
until the container is rebuilt once. What such a container holds is found by the
probe under Verifying, which reads neither the bundles nor the ref record. [What
the rebuild removes, and what to run first](environment-setup.md#a-container-built-before-bundles-were-recorded)
is in the runbook.

### Verifying

`verify` returns a report with one line for each check, `PASS` and the item when
it holds, and `FAIL`, the item and the problem when it does not. It checks that
each file exists, is not empty, has its mode and its directory's mode, and, when
it holds no secret, is exactly the text the profile renders. It also checks
that the container's own git store answers for each account with no VS Code
window attached, that `gh` is signed in as each account with the default active,
and that the include is the last thing in `~/.gitconfig`. It probes the bundles,
which is described below. Then it compares the container with the desired state:
what the container holds and the profile does not declare is a finding, and so
is an entry that needs a rebuild ([Entries that need a
rebuild](#entries-that-need-a-rebuild)): a bundle or the ref. A
finding for one reads `FAIL <section> <name>: differs from the container's
environment, which only a rebuild changes`, such as these two:

- `FAIL bundles terraform: differs from the container's environment, which only
  a rebuild changes`
- `FAIL tool ref: differs from the container's environment, which only a rebuild
  changes`

A container that records no bundles fails with the remedy and with no guess at
what it holds: `FAIL bundles (not recorded): the container was built before
bundles were recorded, and only a rebuild records them`. It fails until the
container is rebuilt once.

The probe is separate from the records of the bundles and the ref, so it
answers for a container whatever they say. It reads one other variable, the
layout record below. There is one check for each bundle, in the canonical
order. It runs the commands of the bundle (`BUNDLE_COMMANDS` in
`gd_kit.profile.bundles`)
through the container user's login shell, the shell of the user's `passwd`
entry started as a login, because the node feature sets the path of the global
npm tools for a login and a plain `docker exec` does not have it. It asks for
each command with `command -v` and reads only the `found <command>` lines of its
own answer, so what a login prints is not taken for a command. A selected
bundle passes as `PASS bundle <name>` when every one of its commands is found,
and a bundle the profile leaves out passes as `PASS no bundle <name>` when none
is. Each fails the other way with the commands named:

- `FAIL bundle terraform: 'terraform', 'terragrunt', 'tflint' are not in the
  container and the profile selects the bundle`
- `FAIL no bundle azure: 'az' is in the container and the profile does not
  select the bundle`

A container that records [the layout from before
bundles](#cross-field-rules) is not expected to lack the commands that layout
installs whatever is selected. A bundle with no other command has no check and
no line, so `gcp` is not listed for such a container, and `python` is checked
for `ruff` alone. A selected bundle is still expected whole.

A `PASS` proves files, modes, text and the answers git gives. It does not prove
that a shell exports a secret, or that an AWS session has not expired. Each
check says where its proof ends:

- A file check proves a regular file that is not empty, with its mode, the mode
  of its directory where one is declared, and, for a file that holds no secret,
  the exact text the profile renders. It does not prove that a secret fragment,
  `~/.git-credentials` or `hosts.yml` holds the right or a current value, that
  an exported AWS session is unexpired, who owns the file, or that any shell
  sources a fragment.
- The include check proves the identity include is in `~/.gitconfig` and is the
  last thing in it. It does not prove that git applies it in a given
  repository, or that nothing overrides it.
- The git store check proves that `git credential fill` inside the container,
  with VS Code's forwarding removed and prompting off, prints a password line
  for `github.com`. It does not prove that the password is valid or unrevoked,
  that an organization routes to the right account, or that the store works
  with a window attached.
- The `gh` check, made when `github.gh` is true, proves that `hosts.yml` lists
  each account and that the default is the active one. It does not prove that
  a token is valid or that `gh auth status` succeeds.
- The bundle probe proves that the container user's login shell finds each
  command of a selected bundle and none of a bundle the profile leaves out,
  except the commands that the layout from before bundles always holds. It
  does not prove that a command runs, that it is the version the bundle pins, or
  that a shell opened another way, such as a plain `docker exec`, has the same
  path.
- The comparison with the desired state proves that nothing undeclared remains
  among the secrets, AWS sessions, `gh` and git accounts, managed files and
  identity routes, and that the container's record of its bundles and ref is
  the profile's. It asks the Mac nothing, and it looks at no file of the
  store but the `*.env` fragments. The record says what the container was built
  with and not what it holds, which is the probe's to say.

### Running it from make

A target acts on one profile and one container, and runs a subcommand of
`python3 -m devcontainer_config.cli` on this machine, given the profile file the
selection found, the container of that profile and the user it runs as. The
subcommand reaches the container with `docker exec` against the engine the
target is aimed at, so the same command works on a local and a remote engine,
and no value is ever on its command line.

- `make push-creds PROFILE=<name>` is `profile-push`. It prints `wrote <item>`
  and `removed <item>` for what it did, and names every failure with the item.
  A build runs it as its last step on every engine, and `make up PROFILE=<name>`
  runs it for a container that exists. A value the keychain does not hold stops
  it, naming the item and the command that stores it,
  `make creds-init PROFILE=<name>`. A step that fails in the container reads
  `<item> failed (exit N)` when it carries a secret, and the cause is found
  with `make exec PROFILE=<name>`, as [Pushing a profile](#pushing-a-profile)
  says.
- `make verify-container PROFILE=<name>` is `profile-verify`. It prints `PASS`
  and the item for each check that holds to standard output, `FAIL`, the item
  and the problem for each that does not to standard error, and the target
  fails when any check failed. After the count of failed checks it prints what
  to run, in two groups so that no item is sent to a command that cannot fix
  it. `For <items>: push the profile again, then check again:` has
  `make push-creds PROFILE=<name>` and `make verify-container PROFILE=<name>`,
  for what a push writes. `For <items>: only a rebuild applies it, then check
  again:` has `make rebuild PROFILE=<name>` and `make verify-container
  PROFILE=<name>`, for a bundle, the ref and every bundle probe, a
  probe that could not be run included. A `github.com` line of
  the credential file whose user part is not a GitHub user name fails as
  `git.accounts (unrecognized)`, since the container holds an account the
  profile does not declare
  ([what a push observes](#pushing-a-profile)). A bundle whose commands are not
  as the profile says fails as `bundle <name>` or `no bundle <name>`
  ([Verifying](#verifying)).
- `make profile-diff PROFILE=<name>` is `profile-diff`. It prints one line for
  each entry the push would add (`+`), change (`~`) or remove (`-`), with its
  section and name and nothing else, and changes nothing. A bundle or the ref
  that needs a rebuild says so. When the container already matches it
  prints one line, `the container matches the profile <name>`. A `github.com`
  line of the credential file whose user part is not a GitHub user name shows as
  `git.accounts (unrecognized)`.

  ```text
  + secrets EXAMPLE_API_TOKEN
  ~ tool ref (needs a rebuild: make rebuild PROFILE=<name>)
  - secrets RETIRED_TOKEN
  ```

- `make creds-init PROFILE=<name>` prompts for each keychain secret of the
  profile whose item is missing, or exists with an empty password, and stores
  it, over the empty item when there is one under the account it stores under.
  It reads and writes nothing of the container, and
  [Host credentials](environment-files.md#host-credentials-hostcreds) describes
  how it stores a value.
- `make ci-git-credentials PROFILE=<name>` signs the git of a GitHub Actions
  runner in, which has no keychain and no credential helper for a push to ask.
  It reads one token on standard input, writes it to `~/.git-credentials` as the
  credential of each account the profile names, and runs `git config --global
  credential.helper store`. The token is never an argument of the target or of
  a command it runs, and no line it prints holds it. It refuses outside GitHub
  Actions, where it would replace the credentials a machine keeps, and it
  refuses to replace a credential file that exists. It reads and writes nothing
  of the container, so a profile with unsaved changes is fine.

A container that is not there stops the first three with the message of the other
container targets, naming the profile.

## Checking a profile

`make profile-check PROFILE_FILE=<path>` validates one `profile.json` by running
`python3 -m gd_kit.profile validate` with the source on the path. The target
hands the path to the command in the environment variable `PROFILE_FILE`, as
`validate --path-env PROFILE_FILE`, and never writes it into a shell command, so
a path that holds shell syntax is one path and runs nothing. Set `PROFILE_FILE`
in the environment when the path holds a `$`, because make expands a `$` in a
variable given as an argument and passes an environment value as it is.

`python3 -m gd_kit.profile validate` prints `approved: <name>` and exits 0 when
the profile is valid. It tells two failures apart, because they call for
different action: a profile that is read and is not valid exits 1, with one
`ERROR:` line for each problem on standard error, each naming the file and where
in the document the problem is, and JSON that does not parse is such a problem;
a run whose file cannot be read, or the path is not supplied, exits 2, with one
`ERROR:` line saying which, because there is no profile to check. A wrong
command line exits 2 as well. Those codes are the module command's, and what a
make target does with them is stated once, in [the commands section of the kit
page](gd-kit.md#commands).

```text
ERROR: dev/profile.json: github.gh: must be a boolean
ERROR: dev/profile.json: aws.output: required when aws.profiles is not empty
```

A line never repeats a value, because a value may be a credential pasted into
the wrong field and an error reaches terminals and CI logs: the place in the
line says which value is wrong and the rule says why. A key or a name the
profile chose is named, since a mapping cannot be read without its keys, and is
written `<redacted>` when it looks like a credential. A string that looks like a
credential is a problem wherever it sits, keys included, and the line gives the
kind of credential it looks like and never its text.

A repository that holds profiles runs the command over each one in CI. Another
caller imports `gd_kit.profile` and calls `load_profile`, which raises
`ProfileError`, or `UnreadableProfileError` for a file that cannot be read. The
`problems` of the error hold the same lines without the `ERROR: <file>:` prefix.

## Writing a profile

`make profile-init PROFILE=<new> FROM=<existing>` writes
`$GD_PROFILES_DIR/profiles/<new>/profile.json` as a copy of the profile
`<existing>` and writes nothing else. A profile holds names only, so the copy
holds the names its source held and no value, and the target asks this machine
for nothing. The developer then edits what differs.

The new name follows [the name grammar](#schema-reference): `repo` is reserved
and a name that ends in `-claude` is refused. It is checked before any path is
built, so a name such as `../x` or `a/b` never reaches the file system. The
target fails, naming the variable and what is wrong, and writes nothing, when:

- `PROFILE` or `FROM` is not set, or is not a name.
- `PROFILE` names a folder under `profiles/` that exists, whether or not it
  holds a `profile.json`. A profile is never replaced, and a folder is never
  merged into.
- `FROM` names a profile that does not exist, which lists the ones that do, or
  one that is not valid, which lists every problem as `make profile-check` does.
- `GD_PROFILES_DIR` is not set, is not a directory, or is not inside a git
  repository.

It prints the file it wrote and the next step: edit the copy, run
`make profile-validate PROFILE=<new>`, and open a pull request in the profiles
repository titled `feat(<new>): add the profile`. It stages and commits
nothing, because a copy is a starting point and not yet the profile.

### The first profile

`FROM` names a profile in `GD_PROFILES_DIR`, the profiles repository, and in no
other folder, and a profiles repository that has just been made holds none. The
first profile is written by hand. The `fixture` profile this repository tracks
at `tests/data/fixture-root/profiles/fixture/profile.json` is not a source for
it, since it is not valid as tracked: it holds placeholders where a real profile
holds account numbers.

1. Make the profiles repository: an empty repository on your git host, cloned
   to this machine. `GD_PROFILES_DIR` is the root of the clone, as
   [Selecting a profile](#selecting-a-profile) describes.
2. Write `profiles/<name>/profile.json` in it, starting from [the example
   above](#example-profile). Replace each `<account-id-...>` placeholder with
   the twelve digits of the account, or leave `aws` with no profiles to use no
   AWS account: `"aws": {"profiles": {}, "export": []}`. The name follows [the
   name grammar](#schema-reference).
3. Run `make profile-validate PROFILE=<name>`. It reads the file as it stands,
   so it needs no commit, and it lists every problem in the file and every item
   this machine lacks ([Checking this machine](#checking-this-machine)).
4. Commit the folder and push the branch, with `git push --set-upstream origin
   <branch>` the first time. Every other target that selects the profile,
   `make creds-init PROFILE=<name>` among them, refuses a folder no commit
   touched, and `FORCE=1` does not change that. A build and a push also refuse
   commits that are not pushed, unless `FORCE=1` says to go on
   ([Selecting a profile](#selecting-a-profile)).

The pushed first branch is the saved state of the first profile. A selection
asks for a commit that touched the folder, a branch with an upstream and no
commit of the folder ahead of it, and no merge. The first branch pushed to an
empty repository is its only branch, so there is nothing to open a pull request
against. The pull request that
[the runbook](environment-setup.md#10-save-the-profile) names is for every
later profile.

`make profile-list` then shows the profile with the state `absent`. It fails
while the repository has no `profiles` folder, so step 2 comes before it. Every
later profile is `make profile-init PROFILE=<new> FROM=<name>`.

## Checking this machine

`make profile-validate PROFILE=<name>` checks that a profile is valid and that
this machine has everything it names. A push resolves each value on this
machine and stops at the first one it cannot find, so the target asks for all
of them first and lists each one that is missing with the command that fixes
it.

It reads the profile as its file stands, whatever git says of it, so an edit is
checked before it is committed. Nothing is built, pushed or recorded from the
file, so the refusal of an unsaved profile that
[the selection](#selecting-a-profile) makes for a build does not apply, and no
container is needed. An item is asked of the same helper a push resolves it
with, so it is ready when a push would find it, except for a keychain item
whose password is empty, which the first item below says.

- Each keychain secret in `secrets`: the keychain holds the item, found by its
  service and by its account when the secret names one. The item is looked up
  and never read, so the password is not in hand, and an item whose password is
  empty is ready here. A push refuses it, naming the item, and the same
  `make creds-init PROFILE=<name>` that stores a missing item stores over an
  empty one under the account it stores under, since it treats an empty
  password as missing. An empty one under another account is not the item it
  updates, and what the run does then is in
  [how it stores](environment-files.md#host-credentials-hostcreds). The fix
  line of an item says to commit the profile folder first when no commit has
  touched it, since `creds-init` selects the profile as a build does and
  refuses a folder that no commit touched.
- Each account that gets a git credential, which is the default and each one an
  organization routes to: the credential helper of this machine answers for it
  on `github.com`.
- Each account, when `github.gh` is true: `gh` is signed in as it. The fix for
  this and the one before is `gh auth login --hostname github.com`, signing in
  as that account.
- The session in `aws.export`: `aws` has one for the profile. The fix is
  `aws sso login --profile <aws-profile>`.

It prints `READY <item>` on standard output for each item that is there and
`MISSING <item>: <problem>. Fix: <command>` on standard error for each one that
is not, then a count. It prints `approved: <name>` last and only when nothing is
missing, so a profile is never called approved while this machine lacks what it
names. The target fails when anything is missing, and when the profile is not
valid, which it reports as `make profile-check` does and before it asks this
machine anything. The items are named as `make verify-container PROFILE=<name>`
names them.

No line holds a value. The answers of the keychain, the credential helper, `gh`
and `aws` are read in memory to see that they came, and dropped, and a message
from one of them is never repeated, because it may quote what it was given. A
command that is not installed stops the check and is named, because a list of
missing items that left it out would be wrong.

## Selecting a profile

A target acts on one profile, named by `PROFILE`. The profiles repository is a
git repository, and `GD_PROFILES_DIR` is the root of a clone of it, so the file
of the profile `demo` is `$GD_PROFILES_DIR/profiles/demo/profile.json`. Neither
variable has a default. The directory may sit inside a larger repository, as
`tests/data` does in this one, because git is only asked about the folder of the
profile.

`python3 -m devcontainer_config.cli profile-resolve` is the one place that
decides what a selection means. It reads `PROFILE`, `GD_PROFILES_DIR`, `ENGINE`
and `FORCE` from the environment, and prints one `KEY=VALUE` line for each of
these keys, in this order, for the shell to read.

- `PROJECT_NAME`: `general-dev`. It is pinned, not taken from the name of the
  folder a checkout sits in, so every container, volume and label is named the
  same on every machine. `repo.PROJECT_NAME` is its one definition, and
  `repo.workspace_name` returns it.
- `PROFILE`: The profile's name.
- `PROFILE_FILE`: The absolute path of `profile.json`.
- `PROFILE_REF`: The highest `profiles/<name>/vX.Y.Z` tag on the last commit
  that touched `profiles/<name>/`, and that commit when it has none. It is the
  commit the guard below checked, so a commit that touches only another
  profile does not move it, and a tag on a later commit is not the ref. A
  container records it.
- `TOOL_REF`: The profile's [`tool_ref`](#tool_ref) as the profile writes it,
  and empty when the profile has none. It is a different value from
  `PROFILE_REF`: that one names a commit of the profiles repository, and this
  one names the release of this repository a container is built from.
- `ENGINE`: `local`, or the instance the profile's `engine` field names.
- `INSTANCE`: The instance the profile's `engine` field names, and empty for a
  profile on the local engine.
- `CONTAINER_NAME` and `WORKSPACE_VOLUME`: `general-dev-<name>`.
- `CLAUDE_VOLUME`: `general-dev-<name>-claude`.

The command prints nothing to standard output and exits 1 when it refuses, and
the message on standard error names the variable and says how to fix it. It
refuses, in this order:

- A `PROFILE` or `GD_PROFILES_DIR` that is not set, or that is empty. Both are
  reported together when both are missing, and a missing `PROFILE` lists the
  profiles the directory holds.
- A `PROFILE` that is not a name: one outside the name grammar above, `repo`,
  or one that ends in `-claude`. It is checked before any path is built, so
  `../x` and `a/b` never reach the file system.
- A `GD_PROFILES_DIR` that is not a directory, that holds a control character,
  or that is not inside a git repository, since the ref and the guard below come
  from git history. A root that git refuses to work in for another reason, such
  as a clone that another user owns, is refused with the first line of what git
  said. A root or a `profiles` folder that the disk refuses to look up or to
  list, such as a root without search permission or a folder above it, is
  refused too, as `ERROR: cannot read <folder>: <reason>`.
- A profile that does not exist, which lists the ones that do, and a profile
  that is not valid, which lists every problem as `make profile-check` does.
- An `ENGINE` that disagrees with the profile. A profile on the local engine
  accepts `ENGINE=local` and no other, a profile on a remote instance accepts
  that instance and no other, and unset is always accepted. The selected engine
  is the profile's.
- A profile folder that has uncommitted changes or commits that are not pushed,
  unless `FORCE=1`. Only `profiles/<name>/` is looked at, so a change to another
  profile does not count. A profile file that git does not show as changed and
  that is still not the committed file is refused as well: one that
  `.gitignore` hides, one with a skip-worktree or assume-unchanged flag, and a
  symbolic link in its place. A branch with no upstream has nothing to compare
  with, so it needs `FORCE=1` as well; on a detached `HEAD` the message says to
  check out a branch and push it with `--set-upstream`. A container records the
  ref of its profile, and a ref that does not describe the file the build read
  would be a false record. `--allow-unsaved` skips this one refusal and no
  other. The make targets that build or push nothing from the file pass it:
  `creds-init`, which reads and writes nothing of the container, and those that
  act on a container that exists without changing it, such as `stop`, `exec`,
  `verify-container` and `profile-diff`, where checking an edit before it is
  saved is the point of the last two. The ones that build or push from the file
  do not. `push-creds` refuses a profile with unsaved changes while
  `profile-validate` and `profile-diff` accept one, so save the profile first.
- A profile folder that no commit has touched, even with `FORCE=1`, because
  there is no ref to record. The message names the commands that commit it.

`make profile-list` shows every profile with the state of its container. It
needs no `PROFILE`, and it reads the local engine's context from `config.env`,
as `make list-containers` does.

`python3 -m devcontainer_config.cli profile-list --local-context <context>`
is the command behind it. It shows every profile with the state of its
container, one line each, found on
every engine by the label `devcontainer.project=general-dev`. A container says
which profile built it in the label `devcontainer.profile`, and its ref in
`devcontainer.profile.ref`. The state is the container's own, `absent` for a
profile that has no container, and `unknown profile` for a container whose
profile file is gone, or that was built before profiles and carries no label. An
engine that cannot answer is a line of its own, `unreachable`, and the exit code
is 1, so one engine being down hides nothing the others reported. `--json`
prints one object for each line.

## Building a profile in CI

A runner has no keychain, no credential helper and no profile of its own, so the
repository tracks the profiles CI builds under `tests/data/profiles`, and a job
sets `GD_PROFILES_DIR` to `tests/data` as
[Selecting a profile](#selecting-a-profile) describes. Each is valid as tracked:
one GitHub account, no secret, no AWS profile, `gh` off and the
`anthropic-oauth` provider, which asks for no value. The `fixture`
profile stays the complete example the unit tests read, in a root of its own at
`tests/data/fixture-root/profiles/fixture/profile.json`: it is not valid as
tracked, so it cannot sit among profiles that are, and it is not what a runner
can build.

- `ci-local` runs on the local engine, which on a runner is its own docker. It
  writes neither `bundles` nor `tool_ref`, so it builds this checkout's own
  `.devcontainer` with the default bundles.
- `ci-bundles` is `ci-local` with `"bundles": ["gcp", "google-workspace",
  "node", "python"]`. It builds this checkout too, with the four bundles that no
  default holds, so every other step of the Dockerfile and every other bundle is
  built, and [the bundle probe](#verifying) has the four default bundles to
  expect absent and has the commands of these four to find in a login shell.
  `ci-local` builds the four default bundles, which are the `aws` step of the
  Dockerfile among them.
- `ci-pinned` is `ci-local` with `"tool_ref": "devcontainer--v1.0.0"` and
  `"bundles": ["aws", "azure", "k8s", "terraform"]`. It is built from the
  `.devcontainer` of that tag on origin and clones origin at it
  ([`tool_ref`](#tool_ref)). The release holds no bundle files, so the profile
  lists the four bundles it installed instead of leaving the choice to the
  default ([the rule](#cross-field-rules)). It ties a required check to the
  frozen content of that release, and [what to do when that content stops
  building, and what a fork without the tag
  sees](adr/0004-bundles-and-tool-ref.md#consequences), is in the decision
  record.
- `ci-ssh` runs on the instance `ci`, the engine that the sshd container of the
  SSH engine job stands in for.

`.github/workflows/integration.yml` has two jobs, and both are required checks
(the list is in [GitHub settings](gd-kit.md#github-settings)).
`ssh-engine-integration` exercises the SSH engine. It builds nothing on it, and
runs `make clean PROFILE=ci-ssh CONFIRM=destroy FORCE=1` on the empty engine,
which finds no container and no volume and exits 0, so the run proves that the
removal reaches the engine. `CONFIRM=destroy` is read only with `ALL=1`, so it
does nothing here.
`profile-build` builds `ci-local`, `ci-bundles` and `ci-pinned`, in that order,
into real containers, and a pull request has no other test of that path. It
checks out the head branch of the pull request,
from the repository it is in, and not the detached merge commit that
`actions/checkout` checks out by default: the [unpushed-work
guard](devcontainer.md#guarding-unpushed-work) that `make check PROFILE=ci-local`
runs reports a commit that no remote ref of the clone holds as unpushed work,
and a detached merge commit is one, while a branch whose upstream is on origin
is carried into the container as a pushed branch. Outside a pull request the
action's defaults apply. It then runs make targets, each with `shell: bash`, in
this order:

- `make devcontainer-cli` installs the devcontainer CLI at the version the
  Makefile pins ([Prerequisites](environment-setup.md#prerequisites)).
- `make init` creates the two private files from their examples. A local build
  seeds `shell.env` into the container, and no build reads the other file.
- `make ci-git-credentials PROFILE=ci-local` signs git in, as
  [Running it from make](#running-it-from-make) describes. The token is the
  job's `GITHUB_TOKEN`, given to that one step as an environment variable and
  read by the target on standard input, so it is on no command line and in no
  script. The job's token can read the repository and nothing else
  (`permissions: contents: read`). The job signs in once, for all three
  profiles. The target never replaces a credential file, so a second sign-in
  would fail, and none is needed: the three profiles name the same account, and
  the credential a pinned build clones origin with is this machine's for the
  host of origin, which the build asks git for by the URL of origin and not by a
  profile. On a runner that is the file this step wrote.

Then each profile in turn, `ci-local` first, has these four steps, one after
another, before the next profile starts:

- `make build PROFILE=<name> FORCE=1` builds the container and pushes the
  profile into it. `FORCE=1` skips the profile guard. The checkout is a pushed
  branch, so the guard may pass without it, which no run has shown yet.
- `make verify-container PROFILE=<name>` and `make check PROFILE=<name>` verify
  the container against the profile and check its repositories. For
  `ci-bundles` the verification is where a bundle that was left out is expected
  to be absent and where the commands of its four bundles are found in a login
  shell, and for `ci-pinned` it checks a container built from the 1.0.0 content
  against the verification of this checkout.
- `make clean PROFILE=<name> CONFIRM=destroy FORCE=1` removes the container
  and its volumes, and runs even when an earlier step failed.

Every step is a make target. The job has a timeout of its own, since the
timeout of the SSH job is sized for a lifecycle probe and not for an image
build. Three builds in one job have not been timed, and the number the job
holds is the one a single build was given.
