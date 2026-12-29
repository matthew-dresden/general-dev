"""The `devcontainer_config` command-line entry point (spec Section 4.5).

`cli` is the only module in this package that calls `sys.exit`: every other
module raises a `*Error` and lets its caller decide what to do about it.
That split is what lets `secrets.py` and every module like it stay callable
directly from a test, while this module's public console entry point,
`main`, is the only place a process exit code is actually produced
(AC-FUNC-006). No private helper and no library function calls `sys.exit`;
`main` calls it exactly once, as the terminal statement of that function's
body.

`lint-secrets` (spec Section 4.6), by default or with `--staged`, scans
whatever is currently staged for the next commit, using
`devcontainer_config.secrets.run_staged_scan`. With `--range <a>..<b>` it
instead scans every commit in that range, oldest first, using
`devcontainer_config.secrets.scan_range` (E2-F1-S2-T1): scanning only the
tip would miss a secret introduced earlier in the range and removed later,
which still reaches the remote in history. Both modes also compare every
scanned line against the keychain secrets of every profile under
`GD_PROFILES_DIR`, read live from this machine (see
`devcontainer_config.secrets.profile_secret_values`): a profile that is not
valid fails the scan naming the profile, a declared secret that cannot be read
is skipped and named on the report line, and a value never reaches stdout,
stderr or the report.
Either mode prints its report and
calls `sys.exit(1)` if it found anything, `sys.exit(0)` otherwise. There is
no flag, environment variable or marker comment on this command that
suppresses a finding: a finding is either real, and fixed, or a false
positive needing human review, per `CLAUDE.md` -- there is no ignore list.

`creds-init` and `shell-block` are the hostcreds wiring (see
`devcontainer_config.hostcreds` for the mechanism's contract). `creds-init`
takes the profile file `make` selected and prompts once, via getpass, for
every keychain secret the profile declares whose keychain item does not exist
yet or holds an empty password, and stores each by piping an
`add-generic-password -U` command to `security -i` on STDIN (`-U` updates an
item that exists, which an item with an empty password is, and which the
keychain refuses to add again) -- the value rides stdin, never argv, mirroring
the argv discipline hostcreds.py documents, and the account is always present
(the profile's, or the secret's own name as the stable default, because
`add-generic-password` without `-a` fails on current macOS). A value carrying
a newline or carriage return is refused before the document is composed, on
the prompt and --stdin paths alike: `security -i` is line-oriented, so a
newline would split the document and execute the remainder of the value as a
second security command. `--stdin NAME` takes exactly one named secret's
value from raw stdin with no prompt, for automation. No value ever reaches
stdout, stderr, argv or a log line on any of these paths.

`ci-git-credentials` signs the git of a CI runner in for the accounts of the profile
`make` selected (see `devcontainer_config.ci_signin`): the token is read from stdin,
never an argument, written to `~/.git-credentials` and to nothing else, and no line it
prints holds it.

`profile-push`, `profile-verify` and `profile-diff` run the engine of
`devcontainer_config.profile_push` and `profile_verify` for one profile and
one container. Each takes `--profile-file`, `--container` and `--user`, loads
and validates the profile, and reaches the container with `docker exec -i -u
<user> <container>` through `hostcreds.subprocess_runner`, read at call time
like the other commands, so a test substitutes a fake there. The push prints
`wrote <item>` and `removed <item>` for what it did and exits 1 naming the
item that failed. Verify prints `PASS <item>` on stdout and `FAIL <item>:
<problem>` on stderr, and exits 1 when any check failed. Diff prints one line
for each difference, `+`, `~` or `-` and a section and a name, and exits 0
whether or not there is any. No line holds a value: a value travels on the
standard input of the one command that writes it.

The hooks are installed and checked by the kit's own commands, `python3 -m
gd_kit.githooks install` and `check`, which `make hooks-install` and `make hooks-check`
run, so this module keeps no copy of either. `hooks-pre-push` (spec Section 4.6) is what
the pre-push hook itself execs (via `make hooks-run-push`): it reads git's own pre-push
stdin contract, derives the pushed range for every ref with
`gd_kit.githooks.ranges_from_push_refs`, and scans each range with `scan_range`, exiting
1 if any of them found something.

`instance-init`, `instance-list`, `instance-status`, `instance-stop`,
`instance-start`, `instance-link`, `instance-cleanup` and `instance-legacy-remove` are
thin handlers over `devcontainer_config.instance_ops` (spec Section 4.5), the engine the
`make instance-*` targets and `make list-instances` also drive. Each handler
resolves the repository root, reads `instance_ops.subprocess_runner` from the
module at call time (so a hermetic test substitutes a fake there, the same
seam the creds commands use), and prints the engine's messages verbatim;
`instance-list` and `instance-status` carry `--json`, which prints exactly
one single-line JSON object per instance (or for the one instance) and no
summary line, for machine consumption. `instance-link` is the one handler
with a check of its own: it refuses an id outside the `i-`-plus-lowercase-hex
shape as a usage error before the store is written, because a typo'd id would
misdirect every power and status operation at once. `instance-legacy-remove` is the
one with no region default: `--region` is passed through as given, an EC2 instance
without it is refused, and the azure and gcp kinds never read it. `engine-remove` is the
SSH engine kind's teardown handler over the same engine: it passes
`forwards.stop_forward` explicitly (read from the `forwards` module at call
time, the same call-time-read discipline), because stopping a daemon means
signalling a process group, which is the one operation in the removal a
runner-seamed fake cannot stand in for.

`container-list` is the containers-side counterpart of `instance-list`, a
thin handler over `devcontainer_config.containers` (the engine `make
list-containers` also drives): one probe per engine -- the local engine,
named by the `--local-context` value the Makefile reads from config.env,
plus every configured instance's context -- and the same
`--json`-one-object-per-row and per-row-degradation contracts the instance
listing established. Each row carries the profile labels of its container.

`profile-resolve` and `profile-list` are the profile selection, thin handlers
over `devcontainer_config.profile_select`. `profile-resolve` reads `PROFILE`,
`GD_PROFILES_DIR`, `ENGINE` and `ALLOW_UNSAVED` from the environment, as the
make targets pass them, and prints the keys a build needs as one `KEY=VALUE`
line each, the way `resolve-instance` prints its block; it prints nothing to
stdout and exits 1 on any refusal, with the operator-facing text on stderr. A
profile
that is not valid exits 1 too, listing every problem. `--allow-unsaved` skips the
refusal of a profile folder that has uncommitted changes or commits that are not
pushed, which the make targets that only act on an existing container pass, and
skips nothing else. `profile-list` merges the
profiles `GD_PROFILES_DIR` holds with the containers every engine reports, and
carries the `--local-context`, `--json` and per-engine degradation contracts of
`container-list`. A folder that holds a `profile.json` under a name the schema
refuses is a `name refused` row, so a profile that cannot be built is listed.

`profile-names` is the names-only half of that selection: every profile
`GD_PROFILES_DIR` holds, one per line, nothing else on stdout, so a caller that
reads the lines reads exactly the names. `lint-legacy-private-files` is the half
of `make lint-private` that names a private file an earlier release kept in the
checkout: the names it looks for are the registry's
(`devcontainer_config.legacy.LEGACY_PRIVATE_FILES`, the one place that spells
them), each finding names the file and says to delete it, and the exit is 1 when
any was found.

`profile-init` and `profile-validate` are the two profile commands that need no
container. Both read `PROFILE` and `GD_PROFILES_DIR` from the environment, as the make
targets pass them, and `profile-init` reads `FROM` too. `profile-init` is a thin handler
over `devcontainer_config.profile_init`: it writes the new profile as a copy of `FROM`,
prints the file it wrote and the next step, and exits 1 on any refusal.
`profile-validate` is one over `devcontainer_config.profile_ready`: it reads the profile
as the file stands, whatever git says of it, loads and validates it, asks this machine
for everything it names, and prints `READY <item>` on stdout and `MISSING <item>:
<problem>. Fix: <command>` on stderr for each one. It prints `approved: <name>` and
exits 0 only when nothing is missing, and exits 1 otherwise. No line holds a value: the
answers of the keychain, the credential helper, `gh` and `aws` are read in memory and
dropped.

`profile-override` is the configuration a build hands `devcontainer up`, a thin handler
over `devcontainer_config.override_config`. It reads what `devcontainer
read-configuration` printed on standard input, takes `KEY=VALUE` settings (the profile
file and ref, the engine kind, the config folder, the workspaces root and the values the
patch for an engine kind is made from), and prints the override JSON on standard output;
it prints nothing to stdout and exits 1 on any refusal.

`lock-subset` is what a build gives the CLI to honor the committed feature
lockfile: a thin handler over `devcontainer_config.feature_lockfile` that
writes, to the file `--out` names, the subset of the committed lock at
`--union` that the override configuration at `--override` resolves, in the
committed file's own order. A feature the committed lock does not hold is a
refusal naming the feature, and nothing is written.

`workspace-guard` runs the unpushed-work guard in a running container. It is a thin
handler over `devcontainer_config.workspace_guard`: it sends, on the standard
input of `docker exec -i -u <user> <container> python3 -I - <workspace>`, a
program built from this checkout that plants this checkout's whole `gd_kit`
package and this checkout's copy of the guard beside each other in a temporary
tree shaped like the repository and runs the guard from that file, so what runs
is this checkout's copy and the kit it imports, whatever the container was built
with, and it ends with the status the guard ended with.

`tool-resolve` is the `tool_ref` of a profile made usable by a build, a thin handler
over `devcontainer_config.tool_ref`. It reads the URL of origin from standard input (a
password in it is refused, and what is left of its user-info is never an argument of any
process), takes `--ref`, `--cache-dir` and `--dev`, resolves the ref against origin,
checks that it contains the oldest release this tool builds from and exports its
`.devcontainer/` folder into a cache folder named for the commit. It prints `TOOL_REF`,
`TOOL_KIND`, `TOOL_COMMIT` and `TOOL_CONFIG_ROOT` as `KEY=VALUE` lines; it prints
nothing to stdout and exits 1 on any refusal. SIGTERM, which `timeout` sends, unwinds it
like a refusal, so what it made in a temporary folder is removed, and it exits 143, the
status a shell shows for that signal.

This module exposes no console script and installs none: its CLI entry is
`python3 -m devcontainer_config.cli` (the form `make creds-init PROFILE=<name>`,
`make lint-secrets` and the postCreate startup-block render all invoke),
so `pyproject.toml` declares no `[project.scripts]` and no build backend.
"""

from __future__ import annotations

import argparse
import enum
import getpass
import json
import re
import shlex
import signal
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from types import FrameType

from gd_kit.githooks import GitHooksError, ranges_from_push_refs
from gd_kit.launch import CompletedProcess
from gd_kit.profile import Profile, ProfileError, load_profile
from gd_kit.profile.cli import approval
from gd_kit.runner import subprocess_runner as git_runner
from gd_kit.secrets_scan import SecretScanError

from devcontainer_config import (
    ci_signin,
    containers,
    feature_lockfile,
    forwards,
    hostcreds,
    instance_ops,
    instances,
    legacy,
    override_config,
    profile_init,
    profile_push,
    profile_ready,
    profile_select,
    profile_state,
    profile_verify,
    repo,
    tool_ref,
    transport,
    transport_azure,
    transport_gcp,
    workspace_guard,
)
from devcontainer_config.secrets import (
    render_lint_report,
    render_range_report,
    run_staged_scan,
    scan_range,
)

_PROG = "devcontainer_config"

# The exit code for a usage error on a command handler that reports one
# itself (rather than letting argparse exit for it): the same code 2
# argparse uses, declared once so the handlers that return it name the
# concept rather than the number.
EXIT_USAGE_ERROR = 2

# What a listing prints for a field that does not apply, so a column never goes blank.
_NO_VALUE = "-"

_LINT_SECRETS_DESCRIPTION = (
    "Scans the content staged for the next commit (the git index, never "
    "the working-tree copy) by default or with --staged. With --range "
    "<a>..<b> it instead scans every commit in that range, oldest first, so "
    "a secret introduced earlier in the range and removed later is still "
    "reported. Either mode exits 1 if any detector finds something, 0 "
    "otherwise. There is no ignore list: no flag, environment variable or "
    "marker comment suppresses a finding. A finding is either real, and "
    "fixed, or a false positive needing human review."
)

_LINT_SECRETS_RANGE_HELP = (
    "Scan every commit in <a>..<b>, oldest first, instead of only the tip. "
    "Scanning only the tip would miss a secret introduced earlier in the "
    "range and removed later, which still reaches the remote in history."
)

_LINT_SECRETS_STAGED_HELP = (
    "Scan the content staged for the next commit (the git index). This is "
    "the default when neither --staged nor --range is given."
)

_HOOKS_PRE_PUSH_DESCRIPTION = (
    "Reads git's pre-push hook stdin contract, one '<local ref> <local "
    "sha> <remote ref> <remote sha>' line per ref being pushed, derives "
    "the pushed range for each ref, and scans every commit in each range for "
    "secrets. This is what 'make hooks-run-push' execs; it is not meant to "
    "be run by hand outside a pre-push hook."
)

_RESOLVE_INSTANCE_DESCRIPTION = (
    "Resolves which instance INSTANCE/DEFAULT_REMOTE_INSTANCE/the sole "
    "configured directory selects (spec Section 4.1.1) and prints the "
    "resolved name plus the statically derivable half of its Section 9 "
    "addressing block (Terragrunt directory, state key, docker context, "
    "parameter prefix, certificate directory) as one KEY=value line per "
    "artifact on stdout, so the shell layer reads values instead of "
    "re-deriving them. Prints nothing to stdout and exits 1 on any "
    "resolution failure, with the operator-facing text on stderr."
)

_RESOLVE_INSTANCE_LOCAL_BACKEND_HELP = (
    "Pass this when the local backend is active (spec Section 1.1): "
    "INSTANCE, if set, is unused on that backend and is reported as a "
    "warning on stderr rather than an error, and nothing is resolved."
)

_PROFILE_RESOLVE_DESCRIPTION = (
    "Resolves the profile PROFILE names under GD_PROFILES_DIR (the root of the "
    "profiles repository, where a profile is profiles/<name>/profile.json) and "
    "prints what a build needs as one KEY=VALUE line per key on stdout: the "
    "pinned project name, the profile, its file and git ref, the engine and "
    "instance it runs on, and the container and volume names. Refuses, with "
    "the operator-facing text on stderr, a variable that "
    "is not set, a name outside the grammar, a directory that is not in a git "
    "repository, an unknown or invalid profile, an ENGINE that disagrees with "
    "the profile, and a profile folder with uncommitted changes or commits that "
    "are not pushed, unless ALLOW_UNSAVED=1 or --allow-unsaved. Prints nothing to "
    "stdout and exits 1 on any refusal."
)

_PROFILE_ALLOW_UNSAVED_HELP = (
    "Do not refuse a profile folder with uncommitted changes or commits that are "
    "not pushed, and nothing else. For a target that acts on a container that "
    "exists and builds or pushes nothing from the profile file; the container "
    "script's own guard reads ALLOW_UNPUSHED, which this leaves alone."
)

_PROFILE_OVERRIDE_DESCRIPTION = (
    "Reads what `devcontainer read-configuration` printed on stdin and prints on "
    "stdout the configuration a build gives `devcontainer up` as its override: the "
    "workspace volume and folder, the container name and the project, profile and ref "
    "labels, the Claude state volume and CLAUDE_CONFIG_DIR, and what the bootstrap of "
    "the engine kind reads. It also sets the features to the core of the base and the "
    "bundles the profile lists, read from the bundles folder of CONFIG_DIR, in place "
    "of the base's own, installs the pipx tools of the bundles through the Python "
    "feature, merges the extensions and the settings of the bundles into the base's, "
    "adds the extensions the profile declares after the bundles' and composes the "
    "profile's postAttachCommand after the base's own, stamps what the profile "
    "declared on the container as labels when it declares it, passes the bundles to "
    "the image build as the argument GD_BUNDLES, which gates the "
    "Dockerfile steps of the bundles no feature installs, and records the bundles and "
    "the tool_ref in the container's environment. The settings are KEY=VALUE "
    "arguments: PROFILE_FILE, PROFILE_REF, ENGINE_KIND (local, ec2, ssh, azure or "
    "gcp), CONFIG_DIR, CONTAINER_WORKSPACES_ROOT and the DEVCONTAINER_* values of the "
    "engine kind. Prints nothing to stdout and exits 1 on any refusal."
)

_PROFILE_OVERRIDE_SETTINGS_HELP = "a setting, as KEY=VALUE"

_LOCK_SUBSET_DESCRIPTION = (
    "Writes the subset of the committed feature lockfile that one build resolves, to "
    "the file --out names: the feature ids the override configuration at --override "
    "resolves, filtered out of the committed lock at --union in the committed file's "
    "own order, which is the order the CLI sorts the lock it computes into, so the "
    "file a build hands the CLI beside its configuration and the lock the CLI computes "
    "match entry for entry under --frozen-lockfile. A feature the committed lock does "
    "not hold is refused naming the feature, and nothing is written: a build installs "
    "only what the lock records, and the record is brought back in step with the "
    "configuration files the way docs/devcontainer.md, The feature lockfile, "
    "describes. Exits 0 when the subset was written and 1 on any refusal."
)

_WORKSPACE_GUARD_DESCRIPTION = (
    "Runs the unpushed-work guard inside a running container, as the user "
    "given, from a program built from this checkout, on the standard input "
    "of `docker exec -i ... python3 -I -`, so the copy in this checkout and "
    "the kit it imports run whatever the container was built with. The guard walks "
    "every repository under the workspace, worktrees, submodules and the "
    "clones under repos/ included, and reports each uncommitted change, each "
    "branch with no upstream, each commit that no remote ref contains, each "
    "stash and each tag whose commit no remote ref contains. It prints the "
    "report on stdout and names repositories and paths, never file contents. A "
    "long report is cut, and its last line says how much was left out. "
    f"Each of {', '.join(workspace_guard.SETTING_ENV_VARS)} that is set in this "
    "process is handed to the guard with `docker exec -e`. "
    "Exits 0 when everything is pushed, 1 when something is not and 2 when the "
    "workspace could not be looked at, a git call did not answer in time or a "
    "setting was refused; any other status is docker's own."
)

_TOOL_RESOLVE_DESCRIPTION = (
    "Resolves the tool_ref of a profile against origin and exports the .devcontainer/ "
    "folder at that commit into the cache folder, which a build then reads instead of "
    "the checkout's own. The URL of origin is read from standard input, as `git remote "
    "get-url origin` prints it, so that its user-info is never an argument of any "
    "process; a password in it is refused. A tag is accepted; a branch or a commit "
    "only with --dev. The ref must be on origin and must contain the oldest release "
    "this tool builds from. Prints TOOL_REF, TOOL_KIND, TOOL_COMMIT and "
    "TOOL_CONFIG_ROOT as KEY=VALUE lines; prints nothing to stdout and exits 1 on any "
    "refusal."
)

_PROFILE_LIST_DESCRIPTION = (
    "One row per container and per profile that has none: every profile "
    "GD_PROFILES_DIR holds with the state of its container (absent when it has "
    "none), every container whose profile file is gone as an unknown profile, "
    "and an engine that cannot answer as an unreachable row. A folder that holds "
    "a profile.json under a name the schema refuses is a row too, name refused, "
    "followed below the table by the reasons. Probes every "
    "engine as container-list does, and the exit code is 1 when any engine "
    "failed to answer or the selection is unusable."
)

_PROFILE_NAMES_DESCRIPTION = (
    "Prints the name of every profile GD_PROFILES_DIR holds, one per line, "
    "sorted. This is the names-only half of the selection that profile-list "
    "shows with container state: the leftover targets read it to tell a "
    "volume a profile selects from one named for a branch. Refuses what the "
    "selection refuses about GD_PROFILES_DIR itself, and exits 1 saying so."
)

_LINT_LEGACY_PRIVATE_FILES_DESCRIPTION = (
    "Fails naming each private file an earlier release's local setup kept in "
    "this checkout, under .devcontainer/, that nothing reads now. The names "
    "are the registry's (devcontainer_config.legacy.LEGACY_PRIVATE_FILES), "
    "the one place that spells them. Each finding names the file and says to "
    "delete it. A checkout holding none prints nothing and exits 0."
)

_PROFILE_INIT_DESCRIPTION = (
    "Writes the profile PROFILE names as a copy of the profile FROM names, as "
    "profiles/<PROFILE>/profile.json under GD_PROFILES_DIR, and prints the file and "
    "the next step: edit it, check it with profile-validate, and open a pull request "
    "in the profiles repository. Refuses a PROFILE that is outside the name grammar, "
    "is reserved, or already exists, and a FROM that does not exist or is not a valid "
    "profile. Writes nothing else and asks this machine for nothing. Prints nothing to "
    "stdout and exits 1 on any refusal."
)

_PROFILE_VALIDATE_DESCRIPTION = (
    "Checks the profile PROFILE names under GD_PROFILES_DIR, as the file stands, "
    "whatever git says of it: that it is valid, and that this machine has everything "
    "it names: a keychain item that holds a password for each secret, a git "
    "credential and a gh sign-in for each account, and an AWS session for the profile "
    "it exports. Prints READY <item> "
    "on stdout for each item that is there and MISSING <item>: <problem>. Fix: "
    "<command> on stderr for each that is not, then approved: <name> and exit 0 when "
    "nothing is missing, or exit 1 when anything is. Reads each answer in memory and "
    "prints no value."
)

_CREDS_INIT_DESCRIPTION = (
    "For every keychain secret the profile in --profile-file declares whose "
    "keychain item does not exist yet, or exists with an empty password, "
    "prompt once (getpass) and store it by piping an add-generic-password "
    "command to 'security -i' on stdin; an item that exists is updated. The "
    "value rides stdin, never argv. Re-probes after storing; exits 0 only "
    "when every keychain secret the profile declares exists, reporting "
    "stored and already-present names."
)

_CREDS_INIT_STDIN_HELP = (
    "Read the value for exactly this one named secret from raw stdin "
    "(one trailing newline stripped; empty input or a value containing a "
    "newline is an error) instead of prompting for it. The automation path; "
    "other missing keychain items still prompt."
)

_CI_GIT_CREDENTIALS_DESCRIPTION = (
    "On a GitHub Actions runner, read one token from stdin (one trailing newline "
    "stripped) and write it to ~/.git-credentials as the credential of each account "
    "the profile in --profile-file names, then point git at that file with the store "
    "helper. The token rides stdin, never argv, and is printed nowhere. Refuses "
    "outside GitHub Actions and refuses to replace a credential file that exists; "
    "prints the file and the account names."
)

_PROFILE_FILE_HELP = (
    "The profile.json the container is to hold, which make selects with PROFILE=<name>."
)

_PROFILE_COMMANDS = (
    (
        "profile-push",
        "Write what a profile declares into a running container.",
        "Make the container hold what the profile declares: its secrets, its exported "
        "AWS sessions, its git and gh accounts, its AWS config and its Claude "
        "settings. Every value is resolved on this machine before anything is written, "
        "and travels on stdin only. Prints 'wrote <item>' or 'removed <item>' for each "
        "change and never a value; exits 1 naming the item that failed.",
    ),
    (
        "profile-verify",
        "Check a running container against what a profile declares.",
        "Check each item the profile declares inside the container, and that the "
        "container holds nothing the profile does not declare. Prints 'PASS <item>' on "
        "stdout and 'FAIL <item>: <problem>' on stderr, never a value, and exits 1 "
        "when any check failed.",
    ),
    (
        "profile-diff",
        "Print what a push of a profile would change in a running container.",
        "Print one line for each difference between what the profile declares and what "
        "the container holds: '+' for what a push would add, '~' for what it would "
        "change and '-' for what it would remove, then the section and the name. "
        "Changes nothing, prints no value, and exits 0 whether or not there is a "
        "difference.",
    ),
)

_SHELL_BLOCK_DESCRIPTION = (
    "Print the hostcreds credential-startup block: the shell-agnostic text "
    "postCreate appends to ~/.bashrc and ~/.zshenv, which sources every "
    "fragment under ~/.hostcreds/ at shell startup. Takes no arguments; "
    "the first line of the output is the idempotence marker."
)


def _newline_value_message(name: str) -> str:
    """The refusal for a value carrying a newline or carriage return.

    `security -i` reads its command document line by line, so a newline
    inside the quoted value would end the command there and run the
    remainder of the value as a second security command. The refusal fires
    before the document is composed, names the credential and never the
    value.
    """
    return (
        f"ERROR: the value given for {name} contains a newline or carriage "
        "return; nothing was stored\n"
        "'security -i' reads one command per line, so a newline inside the "
        "value would split the document and run the remainder as another "
        "security command.\n"
        "Store a value without line breaks, then retry."
    )


def _build_parser() -> argparse.ArgumentParser:
    """The top-level parser, with every subcommand this module exposes.

    A subparser per verb, not a flat set of top-level flags, so adding the
    next command means adding another subparser here, not restructuring
    this one into something that can hold more than one verb.
    """
    parser = argparse.ArgumentParser(
        prog=_PROG,
        description="Entry points devcontainer_config exposes to make targets and "
        "skills.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    lint_secrets_parser = subparsers.add_parser(
        "lint-secrets",
        help="Scan staged content, or a commit range, for secrets (spec Section 4.6).",
        description=_LINT_SECRETS_DESCRIPTION,
    )
    mode_group = lint_secrets_parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--staged", action="store_true", help=_LINT_SECRETS_STAGED_HELP
    )
    mode_group.add_argument(
        "--range", metavar="<a>..<b>", help=_LINT_SECRETS_RANGE_HELP
    )
    lint_secrets_parser.set_defaults(handler=_run_lint_secrets)

    hooks_pre_push_parser = subparsers.add_parser(
        "hooks-pre-push",
        help="Scan every commit in the pushed range, read from stdin (spec Section "
        "4.6).",
        description=_HOOKS_PRE_PUSH_DESCRIPTION,
    )
    hooks_pre_push_parser.set_defaults(handler=_run_hooks_pre_push)

    resolve_instance_parser = subparsers.add_parser(
        "resolve-instance",
        help="Resolve INSTANCE/DEFAULT_REMOTE_INSTANCE and print its addressing block "
        "(spec Section 4.1.1, 9).",
        description=_RESOLVE_INSTANCE_DESCRIPTION,
    )
    resolve_instance_parser.add_argument(
        "--local-backend-active",
        action="store_true",
        help=_RESOLVE_INSTANCE_LOCAL_BACKEND_HELP,
    )
    resolve_instance_parser.set_defaults(handler=_run_resolve_instance)

    instance_init_parser = subparsers.add_parser(
        "instance-init",
        help="Scaffold remote-instances/<name>/terragrunt.hcl for a new instance; "
        "never "
        "deploys.",
        description=_INSTANCE_INIT_DESCRIPTION,
    )
    instance_init_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    instance_init_parser.add_argument(
        "--cloud",
        choices=(
            instances.ENGINE_KIND_EC2,
            instances.ENGINE_KIND_AZURE,
            instances.ENGINE_KIND_GCP,
        ),
        default=instances.ENGINE_KIND_EC2,
        help=_INSTANCE_INIT_CLOUD_HELP,
    )
    instance_init_parser.add_argument(
        "--location", metavar="LOCATION", help=_INSTANCE_INIT_LOCATION_HELP
    )
    instance_init_parser.add_argument(
        "--project", metavar="PROJECT_ID", help=_INSTANCE_INIT_PROJECT_HELP
    )
    instance_init_parser.add_argument(
        "--zone", metavar="ZONE", help=_INSTANCE_INIT_ZONE_HELP
    )
    instance_init_parser.add_argument(
        "--vm-size",
        metavar="VM_SIZE",
        default=None,
        help=_INSTANCE_INIT_VM_SIZE_HELP,
    )
    # instance-init's --region defaults to None rather than _DEFAULT_REGION:
    # "no region was given" must survive the parse, because the azure scaffold
    # refuses a region outright and the EC2 scaffold applies the default
    # itself. The other parsers keep the constant default.
    instance_init_parser.add_argument(
        "--region", default=None, help=_INSTANCE_INIT_REGION_HELP
    )
    instance_init_parser.add_argument("--ami", metavar="AMI_ID", help=_AMI_HELP)
    instance_init_parser.set_defaults(handler=_run_instance_init)

    engine_init_parser = subparsers.add_parser(
        "engine-init",
        help="Scaffold remote-instances/<name>/engine.json for a new SSH engine; never "
        "connects.",
        description=_ENGINE_INIT_DESCRIPTION,
    )
    engine_init_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    engine_init_parser.add_argument(
        "--host", metavar="HOST", required=True, help=_ENGINE_INIT_HOST_HELP
    )
    engine_init_parser.add_argument(
        "--user", metavar="USER", required=True, help=_ENGINE_INIT_USER_HELP
    )
    engine_init_parser.add_argument(
        "--port",
        type=int,
        default=instances.DEFAULT_ENGINE_PORT,
        help=_ENGINE_INIT_PORT_HELP,
    )
    engine_init_parser.add_argument(
        "--docker-addr",
        metavar="ADDR",
        default=instances.DEFAULT_ENGINE_DOCKER_ADDR,
        help=_ENGINE_INIT_DOCKER_ADDR_HELP,
    )
    engine_init_parser.set_defaults(handler=_run_engine_init)

    engine_remove_parser = subparsers.add_parser(
        "engine-remove",
        help="Remove one SSH engine: forward, docker context, local state, "
        "registration.",
        description=_ENGINE_REMOVE_DESCRIPTION,
    )
    engine_remove_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    engine_remove_parser.set_defaults(handler=_run_engine_remove)

    instance_list_parser = subparsers.add_parser(
        "instance-list",
        help="List every configured instance with its live state (spec Section 4.5).",
        description=_INSTANCE_LIST_DESCRIPTION,
    )
    instance_list_parser.add_argument(
        "--json", action="store_true", help=_INSTANCE_JSON_HELP
    )
    instance_list_parser.set_defaults(handler=_run_instance_list)

    container_list_parser = subparsers.add_parser(
        "container-list",
        help=(
            "List this project's containers on the local engine and every "
            "configured instance's engine."
        ),
        description=(
            "One probe per engine, the local engine and every instance under "
            "remote-instances/, filtering on the project label devcontainer.json "
            "stamps its containers with. A failing probe degrades per engine: the "
            "row reports the failure and the listing keeps going, and the exit "
            "code is 1 when any engine failed to answer."
        ),
    )
    container_list_parser.add_argument(
        "--local-context",
        metavar="CONTEXT",
        required=True,
        help=(
            "the local engine's context: LOCAL_DOCKER_CONTEXT when it is "
            "set, otherwise the context docker names active, resolved by "
            "the Makefile through lib.sh's rd_local_context"
        ),
    )
    container_list_parser.add_argument(
        "--json", action="store_true", help=_INSTANCE_JSON_HELP
    )
    container_list_parser.set_defaults(handler=_run_container_list)

    profile_resolve_parser = subparsers.add_parser(
        "profile-resolve",
        help="Resolve PROFILE, GD_PROFILES_DIR and ENGINE and print the keys a build "
        "needs.",
        description=_PROFILE_RESOLVE_DESCRIPTION,
    )
    profile_resolve_parser.add_argument(
        "--allow-unsaved",
        action="store_true",
        help=_PROFILE_ALLOW_UNSAVED_HELP,
    )
    profile_resolve_parser.set_defaults(handler=_run_profile_resolve)

    profile_list_parser = subparsers.add_parser(
        "profile-list",
        help="List every profile with the state of its container, on every engine.",
        description=_PROFILE_LIST_DESCRIPTION,
    )
    profile_list_parser.add_argument(
        "--local-context",
        metavar="CONTEXT",
        required=True,
        help="the local engine's context, as container-list takes it",
    )
    profile_list_parser.add_argument(
        "--json", action="store_true", help=_INSTANCE_JSON_HELP
    )
    profile_list_parser.set_defaults(handler=_run_profile_list)

    profile_names_parser = subparsers.add_parser(
        "profile-names",
        help="Print the names of the profiles GD_PROFILES_DIR holds, one per line.",
        description=_PROFILE_NAMES_DESCRIPTION,
    )
    profile_names_parser.set_defaults(handler=_run_profile_names)

    lint_legacy_parser = subparsers.add_parser(
        "lint-legacy-private-files",
        help="Fail naming each private file an earlier release kept in this checkout.",
        description=_LINT_LEGACY_PRIVATE_FILES_DESCRIPTION,
    )
    lint_legacy_parser.set_defaults(handler=_run_lint_legacy_private_files)

    profile_init_parser = subparsers.add_parser(
        "profile-init",
        help="Write a new profile as a copy of an existing one.",
        description=_PROFILE_INIT_DESCRIPTION,
    )
    profile_init_parser.set_defaults(handler=_run_profile_init)

    profile_validate_parser = subparsers.add_parser(
        "profile-validate",
        help="Check that a profile is valid and that this machine has what it names.",
        description=_PROFILE_VALIDATE_DESCRIPTION,
    )
    profile_validate_parser.set_defaults(handler=_run_profile_validate)

    profile_override_parser = subparsers.add_parser(
        "profile-override",
        help="Print the configuration a build gives devcontainer up for a profile.",
        description=_PROFILE_OVERRIDE_DESCRIPTION,
    )
    profile_override_parser.add_argument(
        "settings", nargs="*", metavar="KEY=VALUE", help=_PROFILE_OVERRIDE_SETTINGS_HELP
    )
    profile_override_parser.set_defaults(handler=_run_profile_override)

    lock_subset_parser = subparsers.add_parser(
        "lock-subset",
        help="Write the subset of the feature lockfile one build resolves.",
        description=_LOCK_SUBSET_DESCRIPTION,
    )
    lock_subset_parser.add_argument(
        "--union",
        required=True,
        metavar="PATH",
        help="The committed feature lockfile the subset is filtered out of.",
    )
    lock_subset_parser.add_argument(
        "--override",
        required=True,
        metavar="PATH",
        help="The override configuration whose features the build resolves.",
    )
    lock_subset_parser.add_argument(
        "--out",
        required=True,
        metavar="PATH",
        help="The file the subset lock is written to.",
    )
    lock_subset_parser.set_defaults(handler=_run_lock_subset)

    workspace_guard_parser = subparsers.add_parser(
        "workspace-guard",
        help="Report work in a container's workspace that exists nowhere else.",
        description=_WORKSPACE_GUARD_DESCRIPTION,
    )
    workspace_guard_parser.add_argument(
        "--container", required=True, help="The container id."
    )
    workspace_guard_parser.add_argument(
        "--user", required=True, help="The container user."
    )
    workspace_guard_parser.add_argument(
        "--workspace", required=True, help="The workspace folder inside the container."
    )
    workspace_guard_parser.set_defaults(handler=_run_workspace_guard)

    tool_resolve_parser = subparsers.add_parser(
        "tool-resolve",
        help="Resolve a pinned tool ref against origin and export its .devcontainer "
        "folder.",
        description=_TOOL_RESOLVE_DESCRIPTION,
    )
    tool_resolve_parser.add_argument(
        "--ref",
        required=True,
        help="The tool_ref: a tag, or with --dev a branch or a commit.",
    )
    tool_resolve_parser.add_argument(
        "--cache-dir",
        required=True,
        metavar="DIR",
        help="TOOL_CACHE_DIR, the absolute folder that holds the exports.",
    )
    tool_resolve_parser.add_argument(
        "--dev",
        action="store_true",
        help="Accept a branch or a commit as well as a tag (DEV=1 of a make target).",
    )
    tool_resolve_parser.set_defaults(handler=_run_tool_resolve)

    instance_status_parser = subparsers.add_parser(
        "instance-status",
        help="Report one instance's live state (spec Section 4.5).",
        description=_INSTANCE_STATUS_DESCRIPTION,
    )
    instance_status_parser.add_argument(
        "name", metavar="NAME", help=_INSTANCE_NAME_HELP
    )
    instance_status_parser.add_argument(
        "--json", action="store_true", help=_INSTANCE_JSON_HELP
    )
    instance_status_parser.set_defaults(handler=_run_instance_status)

    instance_stop_parser = subparsers.add_parser(
        "instance-stop",
        help="Stop one instance's EC2 instance and wait until it reports stopped.",
        description=_INSTANCE_STOP_DESCRIPTION,
    )
    instance_stop_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    instance_stop_parser.add_argument(
        "--region", default=_DEFAULT_REGION, help=_REGION_HELP
    )
    instance_stop_parser.set_defaults(handler=_run_instance_stop)

    instance_start_parser = subparsers.add_parser(
        "instance-start",
        help="Start one instance's EC2 instance and wait for its SSM agent to report "
        "ready.",
        description=_INSTANCE_START_DESCRIPTION,
    )
    instance_start_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    instance_start_parser.add_argument(
        "--region", default=_DEFAULT_REGION, help=_REGION_HELP
    )
    instance_start_parser.set_defaults(handler=_run_instance_start)

    instance_link_parser = subparsers.add_parser(
        "instance-link",
        help="Record one instance's EC2 id in the per-instance id store.",
        description=_INSTANCE_LINK_DESCRIPTION,
    )
    instance_link_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    instance_link_parser.add_argument(
        "--instance-id", metavar="INSTANCE_ID", required=True, help=_INSTANCE_ID_HELP
    )
    instance_link_parser.set_defaults(handler=_run_instance_link)

    instance_cleanup_parser = subparsers.add_parser(
        "instance-cleanup",
        help="Tear down everything one instance scattered outside its Terragrunt "
        "directory.",
        description=_INSTANCE_CLEANUP_DESCRIPTION,
    )
    instance_cleanup_parser.add_argument(
        "name", metavar="NAME", help=_INSTANCE_NAME_HELP
    )
    instance_cleanup_parser.add_argument(
        "--region", default=_DEFAULT_REGION, help=_REGION_HELP
    )
    instance_cleanup_parser.set_defaults(handler=_run_instance_cleanup)

    instance_legacy_remove_parser = subparsers.add_parser(
        "instance-legacy-remove",
        help="Remove the legacy entry from one instance's store.",
        description=_INSTANCE_LEGACY_REMOVE_DESCRIPTION,
    )
    instance_legacy_remove_parser.add_argument(
        "name", metavar="NAME", help=_INSTANCE_NAME_HELP
    )
    instance_legacy_remove_parser.add_argument(
        "--region", default=None, help=_INSTANCE_LEGACY_REMOVE_REGION_HELP
    )
    instance_legacy_remove_parser.add_argument(
        "--profile", default=None, help=_INSTANCE_LEGACY_REMOVE_PROFILE_HELP
    )
    instance_legacy_remove_parser.set_defaults(handler=_run_instance_legacy_remove)

    creds_init_parser = subparsers.add_parser(
        "creds-init",
        help="Prompt once for each missing keychain secret the profile declares.",
        description=_CREDS_INIT_DESCRIPTION,
    )
    creds_init_parser.add_argument(
        "--profile-file", metavar="PATH", required=True, help=_PROFILE_FILE_HELP
    )
    creds_init_parser.add_argument(
        "--stdin", metavar="NAME", help=_CREDS_INIT_STDIN_HELP
    )
    creds_init_parser.set_defaults(handler=_run_creds_init)

    ci_git_credentials_parser = subparsers.add_parser(
        "ci-git-credentials",
        help="Sign a CI runner's git in for the accounts the profile names, from "
        "stdin.",
        description=_CI_GIT_CREDENTIALS_DESCRIPTION,
    )
    ci_git_credentials_parser.add_argument(
        "--profile-file", metavar="PATH", required=True, help=_PROFILE_FILE_HELP
    )
    ci_git_credentials_parser.set_defaults(handler=_run_ci_git_credentials)

    for name, help_text, description in _PROFILE_COMMANDS:
        profile_command_parser = subparsers.add_parser(
            name, help=help_text, description=description
        )
        profile_command_parser.add_argument(
            "--profile-file", metavar="PATH", required=True, help=_PROFILE_FILE_HELP
        )
        profile_command_parser.add_argument(
            "--container", required=True, help="The container id."
        )
        profile_command_parser.add_argument(
            "--user", required=True, help="The container user."
        )
        profile_command_parser.set_defaults(handler=_PROFILE_HANDLERS[name])

    shell_block_parser = subparsers.add_parser(
        "shell-block",
        help="Print the hostcreds shell-startup block postCreate appends to both rc "
        "files.",
        description=_SHELL_BLOCK_DESCRIPTION,
    )
    shell_block_parser.set_defaults(handler=_run_shell_block)

    secrets_vault_parser = subparsers.add_parser(
        "secrets-vault",
        help="Print the azure Key Vault name recorded for one instance's engine "
        "address.",
        description=_SECRETS_VAULT_DESCRIPTION,
    )
    secrets_vault_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    secrets_vault_parser.set_defaults(handler=_run_secrets_vault)

    azure_wait_agent_parser = subparsers.add_parser(
        "azure-wait-agent",
        help="Wait until one azure instance's VM reports running and its VM agent "
        "Ready.",
        description=_AZURE_WAIT_AGENT_DESCRIPTION,
    )
    azure_wait_agent_parser.add_argument(
        "name", metavar="NAME", help=_INSTANCE_NAME_HELP
    )
    azure_wait_agent_parser.set_defaults(handler=_run_azure_wait_agent)

    gcp_zone_parser = subparsers.add_parser(
        "gcp-zone",
        help="Print the gcp zone one instance's address record names.",
        description=_GCP_ZONE_DESCRIPTION,
    )
    gcp_zone_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    gcp_zone_parser.set_defaults(handler=_run_gcp_zone)

    gcp_project_parser = subparsers.add_parser(
        "gcp-project-id",
        help="Print the gcp project id one instance's address record names.",
        description=_GCP_PROJECT_DESCRIPTION,
    )
    gcp_project_parser.add_argument("name", metavar="NAME", help=_INSTANCE_NAME_HELP)
    gcp_project_parser.set_defaults(handler=_run_gcp_project_id)

    gcp_secrets_prefix_parser = subparsers.add_parser(
        "gcp-secrets-prefix",
        help="Print the Secret Manager prefix one instance's address record names.",
        description=_GCP_SECRETS_PREFIX_DESCRIPTION,
    )
    gcp_secrets_prefix_parser.add_argument(
        "name", metavar="NAME", help=_INSTANCE_NAME_HELP
    )
    gcp_secrets_prefix_parser.set_defaults(handler=_run_gcp_secrets_prefix)

    gcp_applied_checksum_parser = subparsers.add_parser(
        "gcp-applied-checksum",
        help="Wait until one gcp instance's VM has applied the published TLS material.",
        description=_GCP_APPLIED_CHECKSUM_DESCRIPTION,
    )
    gcp_applied_checksum_parser.add_argument(
        "name", metavar="NAME", help=_INSTANCE_NAME_HELP
    )
    gcp_applied_checksum_parser.set_defaults(handler=_run_gcp_applied_checksum)

    return parser


_INSTANCE_INIT_DESCRIPTION = """\
Scaffold remote-instances/<name>/terragrunt.hcl for a new instance.

Writes the one file a new instance requires, from the embedded template the
contract remote-instances/README.md fixes. Never runs Terragrunt: applying
the file is `make instance-deploy`'s job. The default AMI is Canonical's
current Ubuntu 24.04 arm64 image, resolved through SSM in the --region
value -- which is used ONLY for that AMI lookup and the scaffolded
availability zone, never as the deployment region; the deployment region is
REMOTE_AWS_REGION, which has no default. Pass --ami to pin one by hand
instead.
"""

_ENGINE_INIT_DESCRIPTION = """\
Scaffold remote-instances/<name>/engine.json for a new SSH engine.

Writes the one manifest a generic SSH endpoint with Docker requires: a
host, a user, and optional port and docker-socket values. No AWS, no
Terragrunt, no Parameter Store, no certificates -- the manifest is the
whole declaration, validated before anything is written. Never connects:
the transport that consumes it, `devcontainer_config.transport_ssh`, runs
later, at connect time (`make connect-start INSTANCE=<name>`, which
dispatches on the engine's own kind).
"""

_INSTANCE_LIST_DESCRIPTION = """List every configured instance with its live state.

Prints one aligned row per instance -- EC2 power state, recorded id,
Parameter Store material, client certificate, forwarded port and docker
context -- then a summary line. The probes are kind-aware: an SSH engine
runs no EC2 probe at all and answers one engine reachability probe in
their place, so its EC2-only columns print a dash. A probe that could not
answer prints a dash in its column; the first failure's reason is reported
on stderr and the command exits 1, so one unreachable surface degrades its
own row instead of suppressing the listing. With --json, prints exactly
one single-line JSON object per instance (the same fields, lookup_error
included) and no summary line, so scripts consume one object per line.
"""

_INSTANCE_STATUS_DESCRIPTION = """\
One instance's live state, in the columns instance-list renders.

With --json, prints exactly one single-line JSON object (the same fields
instance-list --json prints per row, lookup_error included). Exits 1 when
any probe failed; the object still prints.
"""
_INSTANCE_STOP_DESCRIPTION = (
    "Stop one instance's EC2 instance and poll until EC2 reports it stopped. "
    "Idempotent: an already-stopped instance returns immediately. Requires the "
    "id `make instance-link` (or instance-deploy) recorded."
)

_INSTANCE_START_DESCRIPTION = (
    "Start one instance's EC2 instance, then poll until its SSM agent reports "
    "ready. Requires the id `make instance-link` (or instance-deploy) recorded."
)

_INSTANCE_LINK_DESCRIPTION = (
    "Record an EC2 instance id in the instance's per-instance id store, the "
    "place the power and status operations read it from. instance-deploy does "
    "this automatically; run it by hand only after re-provisioning outside make."
)

_INSTANCE_CLEANUP_DESCRIPTION = """Tear down one instance's out-of-band state.

Deletes every SSM parameter under an EC2 instance's prefix, or the five
Secret Manager secrets a gcp instance's publish and payload paths wrote;
then removes its docker context, and deletes its certificate-material
directory (the recorded instance-id file and the engine address record
included). Every operation is attempted even after an earlier one failed;
all failures are raised together at the end. The remote-state store is
deliberately out of scope: each instance's store is derived from its own
name in its cloud root, so its lifecycle is a Terragrunt/backend concern.
"""

_INSTANCE_LEGACY_REMOVE_DESCRIPTION = """Remove the legacy entry of one instance.

Earlier releases published a profile map to the store of the instance's engine: a
Parameter Store parameter on EC2, a Key Vault secret on azure, a Secret Manager secret
on gcp. Nothing reads it. This deletes that one entry, by its exact name, and prints
`removed` or, when it is not there (a second run), `absent`. A failure the store
reports, such as a denied permission, stops with its cause and exits 1; it is never
read as `absent`. An ssh engine has no store and is refused. `make push-secrets` runs
this after it publishes.
"""

_INSTANCE_LEGACY_REMOVE_REGION_HELP = (
    "AWS region the parameter was published to. Required for an EC2 instance, "
    "which has no default here (make push-secrets passes REMOTE_AWS_REGION); "
    "the azure and gcp kinds ignore it."
)

_INSTANCE_LEGACY_REMOVE_PROFILE_HELP = (
    "AWS profile the parameter was published with. Required for an EC2 instance, "
    "which has no default here: the delete is made as this profile whatever the "
    "environment exports (make push-secrets passes REMOTE_AWS_PROFILE); the azure "
    "and gcp kinds ignore it."
)

# The region default every aws-touching instance subcommand applies, the same
# default the make instance-* targets apply (spec Section 4.5's worked
# example). Sourced from `instance_ops.DEFAULT_REGION`, the one definition
# site, so the four parsers that use it and the scaffold's own default
# cannot drift.
_DEFAULT_REGION = instance_ops.DEFAULT_REGION

_INSTANCE_NAME_HELP = "The instance name (a project name, e.g. acme)."

_REGION_HELP = (
    "AWS region the operation targets (default: us-east-1, the same default "
    "the make instance-* targets apply)."
)

# instance-init's --region deliberately carries its own help text, distinct
# from _REGION_HELP: the scaffold uses the value only to resolve the default
# AMI from SSM and to derive the availability_zone it writes, while the
# deployment itself runs in whatever REMOTE_AWS_REGION names at make
# instance-deploy time. Sharing the generic wording would let a scaffold-time
# flag read as the deployment region, which it is not. The default is
# us-east-1 -- instance_ops.DEFAULT_REGION, applied by the scaffold when the
# flag is omitted.
_INSTANCE_INIT_REGION_HELP = (
    "Region for the scaffold-time AMI lookup and the written availability "
    "zone ONLY (default: us-east-1). Not the deployment region: the "
    "deployment runs in REMOTE_AWS_REGION, which has no default. EC2 only: "
    "the azure kind refuses it and takes --location instead, the gcp kind "
    "takes --zone (deriving its region from the zone)."
)

_INSTANCE_INIT_CLOUD_HELP = (
    "Which cloud the scaffold writes the deployment for: ec2 (the default), "
    "azure, or gcp. Azure requires --location; gcp requires --project and "
    "--zone. The azure kind is reached through an azure relay and the gcp "
    "kind through a gcloud IAP tunnel, rather than SSM."
)

_INSTANCE_INIT_LOCATION_HELP = (
    "The azure location the VM and its vnet deploy into (required when --cloud azure; "
    "no default)."
)

_INSTANCE_INIT_PROJECT_HELP = (
    "The gcp project id the VM and its VPC deploy into (required when --cloud gcp; no "
    "default)."
)

_INSTANCE_INIT_ZONE_HELP = (
    "The gcp zone the VM deploys into (required when --cloud gcp; no "
    "default). The region is derived from the zone -- us-east1-b means "
    "us-east1 -- never chosen separately."
)

_INSTANCE_INIT_VM_SIZE_HELP = (
    "The VM size the scaffold writes; the default is per cloud -- azure "
    f"{instance_ops.DEFAULT_AZURE_VM_SIZE}, gcp "
    f"{instance_ops.DEFAULT_GCP_VM_SIZE}. --cloud azure or gcp only."
)

_AMI_HELP = (
    "Pin this AMI id instead of resolving Canonical's current Ubuntu 24.04 arm64 image "
    "from SSM."
)

_ENGINE_INIT_HOST_HELP = (
    "The SSH engine's host: a bare hostname or address, with no URL scheme."
)

_ENGINE_INIT_USER_HELP = "The user the SSH engine is reached as."

_ENGINE_INIT_PORT_HELP = (
    f"The engine's SSH port (default: {instances.DEFAULT_ENGINE_PORT})."
)

_ENGINE_INIT_DOCKER_ADDR_HELP = (
    "The docker socket on the engine: an absolute Unix socket path or a "
    "'tcp://<host>:<port>' URL "
    f"(default: {instances.DEFAULT_ENGINE_DOCKER_ADDR}). Linux endpoints "
    "usually serve an absolute Unix socket path; a Windows endpoint needs a "
    "tcp destination, because Windows OpenSSH cannot forward to named pipes "
    "or Unix sockets: enable Docker Desktop's 'Expose daemon on "
    "tcp://localhost:2375 without TLS' and pass tcp://localhost:2375."
)

_INSTANCE_JSON_HELP = (
    "Print machine-readable output instead of the table: exactly one "
    "single-line JSON object per instance (instance-list) or for the one "
    "instance (instance-status), lookup_error included, and no summary line."
)

_ENGINE_REMOVE_DESCRIPTION = """Remove one SSH engine whole.

Refuses anything it cannot remove truthfully: the instance must be an SSH
engine (an EC2 instance is refused, naming make instance-destroy), and no
container carrying this project's label may still exist on the engine's
docker context (the remedy is `make clean PROFILE=<name>` for each profile
that has one, whose own unpushed-work guard still applies). Then, in order:
the engine's forward is
stopped, its docker context is removed (an absent one is reported as the
desired state, never a failure), its certificate-material directory is
deleted -- the forward record and log live there -- and
remote-instances/<name>, the registration engine-init wrote, is removed.
Every removal is attempted even after an earlier one failed; all failures
are raised together at the end.
"""

_INSTANCE_ID_HELP = (
    "The EC2 instance id to record, shaped i- followed by lowercase hex "
    "(what Terragrunt's instance_id output carries)."
)

# The EC2 instance-id shape `instance-link` accepts: `i-` followed by one or
# more lowercase hex characters. The store itself (`instance_ops.link_id`)
# only refuses an empty value, so this is the one place the shape is checked,
# before a typo'd id becomes the thing every power operation addresses.
_INSTANCE_ID_PATTERN = re.compile(r"i-[0-9a-f]+")

_INSTANCE_ID_MALFORMED_MESSAGE = (
    "ERROR: --instance-id must look like i-0123456789abcdefg (i- followed by "
    "lowercase hex)\n"
    "The recorded id is what every power and status operation addresses, so a "
    "typo here misdirects them all at once.\n"
    "Copy the id from Terragrunt's instance_id output, then retry."
)

# The columns the instance-list table (and the single-row instance-status
# table) renders, in order. A probe that could not answer renders as a dash
# via the `_tri_state`/dash conventions in `_instance_row_values`.
_INSTANCE_TABLE_HEADER = (
    "INSTANCE",
    "STATE",
    "ID",
    "PARAMS",
    "CERTS",
    "FORWARD",
    "CONTEXT",
)

# The note printed when `remote-instances/` configures no instance at all:
# a listing of zero instances is an ordinary state, not an error.
_NO_INSTANCES_MESSAGE = "No instances configured under remote-instances/."


def _tri_state(value: bool | None) -> str:
    """`yes`/`no` for a probe that answered, `-` for one that could not."""
    if value is None:
        return "-"
    return "yes" if value else "no"


def _instance_row_values(
    row: instance_ops.InstanceState, root: Path
) -> tuple[str, ...]:
    """One table row for `row`, every unanswerable probe rendered as a dash.

    The STATE column is kind-aware: an SSH engine row carries the
    reachability probe's answer (`ok`/`unreachable`), the one liveness
    question its kind has; an azure row carries the VM power state its
    instance view reported; a gcp row carries the VM status its instance
    describe reported (RUNNING, TERMINATED and classmates); and an EC2 row
    carries the EC2 power state.
    The kind-only probes a row never ran (`ec2_state` on azure, and the
    reverse) stay None there, which renders as the same dash an
    unanswerable probe gets.
    """
    if row.context_exists is True:
        context = instances.docker_context(root, row.name)
    elif row.context_exists is False:
        context = "absent"
    else:
        context = "-"
    if row.engine_reachable is not None:
        state_column = "ok" if row.engine_reachable else "unreachable"
    elif row.azure_state is not None:
        state_column = row.azure_state
    elif row.gcp_state is not None:
        state_column = row.gcp_state
    else:
        state_column = row.ec2_state or "-"
    return (
        row.name,
        state_column,
        row.recorded_id or "-",
        _tri_state(row.params_present),
        _tri_state(row.certs_present),
        str(row.forward_port) if row.forward_port is not None else "-",
        context,
    )


def _print_instance_table(
    rows: Sequence[instance_ops.InstanceState], root: Path
) -> None:
    """The aligned table: one header row, then one row per `InstanceState`.

    Every column is padded to the widest value it carries, so the table
    reads as columns regardless of name or context length.
    """
    values = [_instance_row_values(row, root) for row in rows]
    widths = [
        max(len(header), *(len(row[column]) for row in values))
        for column, header in enumerate(_INSTANCE_TABLE_HEADER)
    ]
    header = "  ".join(
        column.ljust(width)
        for column, width in zip(_INSTANCE_TABLE_HEADER, widths, strict=True)
    ).rstrip()
    print(header)
    for row in values:
        print(
            "  ".join(
                value.ljust(width) for value, width in zip(row, widths, strict=True)
            ).rstrip()
        )


def _report_probe_failures(rows: Sequence[instance_ops.InstanceState]) -> int:
    """Print one stderr line per row whose probes failed; exit 1 if any did.

    The listing itself always prints first; this is the per-row degradation
    the module docstring promises, so one unreachable surface names itself
    on stderr without suppressing what the other instances answered.
    """
    failed = [(row, row.lookup_error) for row in rows if row.lookup_error is not None]
    for row, error in failed:
        print(f"ERROR: {row.name}: {error}", file=sys.stderr)
    return 1 if failed else 0


def _run_instance_init(args: argparse.Namespace) -> int:
    """Scaffold the one file a new instance requires; print the guidance verbatim.

    `instance_ops.scaffold` raises `ScaffoldError` on any refusal (an
    invalid name, an unknown cloud, a cloud-specific input missing or one
    belonging to another cloud, an existing directory, an unresolvable
    AMI), which `main` converts into exit 1 -- there is no failure this
    handler reports as anything but that exception. `region` is passed
    through unset when the flag was omitted, so the scaffold sees "not
    given" and applies its own EC2 default; `vm_size` is passed through
    unset the same way, and each VM kind applies its own constant default.
    """
    root = repo.find_root(Path.cwd())
    result = instance_ops.scaffold(
        root,
        args.name,
        cloud=args.cloud,
        region=args.region,
        ami=args.ami,
        location=args.location,
        project=args.project,
        zone=args.zone,
        vm_size=args.vm_size,
        runner=instance_ops.subprocess_runner,
    )
    for message in result.messages:
        print(message)
    return 0


def _run_engine_init(args: argparse.Namespace) -> int:
    """Scaffold the one manifest a new SSH engine requires; print the guidance verbatim.

    The engine-kind counterpart of `_run_instance_init`, over
    `instance_ops.scaffold_engine`: field-level refusals reach this handler
    only as `ScaffoldError`s (the engine wraps them), which `main` converts
    into exit 1; there is no failure this handler reports as anything but
    that exception.
    """
    root = repo.find_root(Path.cwd())
    result = instance_ops.scaffold_engine(
        root,
        args.name,
        host=args.host,
        port=args.port,
        user=args.user,
        docker_addr=args.docker_addr,
        runner=instance_ops.subprocess_runner,
    )
    for message in result.messages:
        print(message)
    return 0


def _run_instance_list(args: argparse.Namespace) -> int:
    """List every configured instance's live state, or one JSON object per row.

    The runner is `instance_ops.subprocess_runner`, read from the module at
    call time so a hermetic test substitutes a fake there. --json keeps
    stdout to exactly one single-line JSON object per row (no summary), so a
    consumer can stream it; the summary line and the aligned table are the
    human modes' output only.
    """
    root = repo.find_root(Path.cwd())
    rows = instance_ops.list_state(root, runner=instance_ops.subprocess_runner)
    if not rows:
        print(_NO_INSTANCES_MESSAGE, file=sys.stderr)
        return 0
    if args.json:
        for row in rows:
            print(json.dumps(asdict(row)))
    else:
        _print_instance_table(rows, root)
        failed_count = sum(1 for row in rows if row.lookup_error is not None)
        summary = f"{len(rows)} instance(s) listed"
        if failed_count:
            summary += f", {failed_count} with probe errors"
        print(summary)
    return _report_probe_failures(rows)


def _print_container_table(rows: Sequence[containers.EngineContainers]) -> None:
    """The aligned table: one header row, then one row per container, or per
    engine that holds none or could not answer.

    Every column is padded to the widest value it carries, the same shape
    `_print_instance_table` gives the instance fleet, so the two listings
    read as one surface.
    """
    header = ("CONTAINER", "PROFILE", "REF", "STATE", "IMAGE", "CREATED", "ENGINE")
    values: list[tuple[str, ...]] = []
    for row in rows:
        if row.containers is None:
            values.append(_engine_only_values("unreachable", row.engine))
        elif not row.containers:
            values.append(_engine_only_values("none", row.engine))
        else:
            values.extend(
                (
                    c.name,
                    c.profile or _NO_VALUE,
                    c.ref or _NO_VALUE,
                    c.state,
                    c.image,
                    c.created,
                    row.engine,
                )
                for c in row.containers
            )
    _print_aligned(header, values)


def _engine_only_values(state: str, engine: str) -> tuple[str, ...]:
    """The container table's line for an engine that holds no container or could not
    answer."""
    return (*(_NO_VALUE,) * 3, state, _NO_VALUE, _NO_VALUE, engine)


def _print_aligned(header: Sequence[str], values: Sequence[Sequence[str]]) -> None:
    """`header` and `values` as rows, every column padded to the widest value it
    carries."""
    widths = [
        max(len(h), *(len(v[column]) for v in values)) if values else len(h)
        for column, h in enumerate(header)
    ]
    print("  ".join(h.ljust(w) for h, w in zip(header, widths, strict=True)).rstrip())
    for value in values:
        print(
            "  ".join(v.ljust(w) for v, w in zip(value, widths, strict=True)).rstrip()
        )


def _report_container_probe_failures(
    rows: Sequence[containers.EngineContainers],
) -> int:
    """One stderr line per engine whose probe failed; exit 1 if any did.

    The listing always prints first, so one unreachable engine names itself
    without suppressing what the other engines answered -- the same
    per-row degradation `_report_probe_failures` gives the instance fleet.
    """
    failed = [(row, row.lookup_error) for row in rows if row.lookup_error is not None]
    for row, error in failed:
        print(f"ERROR: {row.engine} (context {row.context}): {error}", file=sys.stderr)
    return 1 if failed else 0


def _run_container_list(args: argparse.Namespace) -> int:
    """List this project's containers on every engine, or one JSON object per row.

    The runner is `containers.subprocess_runner`, read from the module at
    call time so a hermetic test substitutes a fake there -- the same seam
    the instance handlers use. --json keeps stdout to exactly one
    single-line JSON object per engine row (no summary); the aligned table
    and the summary line are the human mode's output only. The exit code is
    1 when any engine failed to answer, the degradation contract
    `_report_probe_failures` established for the instance listing.
    """
    root = repo.find_root(Path.cwd())
    rows = containers.list_containers(
        root, args.local_context, runner=containers.subprocess_runner
    )
    if args.json:
        for row in rows:
            print(json.dumps(asdict(row)))
        return _report_container_probe_failures(rows)
    _print_container_table(rows)
    failed_count = sum(1 for row in rows if row.lookup_error is not None)
    total = sum(len(row.containers) for row in rows if row.containers is not None)
    summary = f"{total} container(s) listed across {len(rows)} engine(s)"
    if failed_count:
        summary += f", {failed_count} with probe errors"
    print(summary)
    return _report_container_probe_failures(rows)


def _run_profile_names(args: argparse.Namespace) -> int:
    """Print the name of every profile GD_PROFILES_DIR holds, one per line.

    The names are `profile_select.known_profiles`'s, read from the process
    environment the way the make targets pass it, sorted there. Nothing else is
    printed, so a caller that reads the lines reads exactly the names, and a
    refusal is the selection's own message on stderr with exit 1.
    """
    del args
    for name in profile_select.known_profiles_from_environment():
        print(name)
    return 0


def _run_lint_legacy_private_files(args: argparse.Namespace) -> int:
    """Fail naming each private file an earlier release kept in this checkout.

    The names are `legacy.LEGACY_PRIVATE_FILES`'s, the registry the
    repository-wide superseded-interface scan lets spell them. The checkout is
    `repo.find_root(Path.cwd())`, the root every file-reading handler resolves.
    Each finding goes to stderr naming the file's path in the checkout and the
    command that deletes it, and the exit is 1 when any was found, so `make
    lint` fails on it as on its other findings. A checkout holding none prints
    nothing on either stream.
    """
    del args
    root = repo.find_root(Path.cwd())
    found = [name for name in legacy.LEGACY_PRIVATE_FILES if (root / name).exists()]
    for name in found:
        print(
            f"ERROR: {name} is a private file an earlier release kept, and "
            "nothing reads it now. A profile holds what it carried. Delete it: "
            f"rm {name}",
            file=sys.stderr,
        )
    return 1 if found else 0


def _run_profile_resolve(args: argparse.Namespace) -> int:
    """Resolve the profile the environment selects and print the keys a build needs.

    `PROFILE`, `GD_PROFILES_DIR`, `ENGINE` and `ALLOW_UNSAVED` are read from the
    process environment, as the make targets pass them, and the decisions are
    `profile_select.resolve`'s. Nothing is printed to stdout unless every check passed,
    so a caller that reads the lines never reads a half answer. `--allow-unsaved` is for
    a target that builds and pushes nothing from the file.
    """
    selection = profile_select.resolve_from_environment(
        allow_unsaved=args.allow_unsaved
    )
    print(profile_select.render(selection), end="")
    return 0


def _run_profile_init(args: argparse.Namespace) -> int:
    """Write the new profile `PROFILE` names as a copy of `FROM`, and print the next
    step.

    The variables are read from the process environment, as the make target passes them,
    and the decisions are `profile_init.init_profile`'s. Nothing is printed unless the
    profile was written.
    """
    for line in profile_init.init_from_environment().lines():
        print(line)
    return 0


def _run_profile_validate(args: argparse.Namespace) -> int:
    """Check the profile `PROFILE` names, then check this machine holds what it names.

    The profile is read as the file stands (`profile_select.locate_from_environment`),
    so a profile that is edited and not yet committed is checked, and an invalid one
    fails with every problem as `make profile-check` lists them. The runner is
    `hostcreds.subprocess_runner`, read at call time so a hermetic test substitutes a
    fake there. The items that are there go to stdout and each missing one to stderr
    with its fix, and `approved: <name>` is printed only when nothing is missing, so a
    profile is never called approved while the machine lacks what it names.

    The fix of a keychain item is the `creds-init` target, which refuses a folder that
    no commit touched, so whether one did is asked of git (`git_runner`, the runner the
    selection reads the profiles repository with) and decides the fix the line prints.
    """
    located = profile_select.locate_from_environment()
    profile = located.profile
    readiness = profile_ready.check(
        profile,
        hostcreds.subprocess_runner,
        committed=profile_ready.folder_is_committed(
            located.root, profile.name, git_runner
        ),
        profile_dir=located.path.parent,
    )
    for line in readiness.ready_lines():
        print(line)
    for line in readiness.missing_lines():
        print(line, file=sys.stderr)
    if not readiness.ok:
        count = len(readiness.missing)
        print(
            f"{count} {'item is' if count == 1 else 'items are'} missing, "
            f"so this machine is not ready for the profile {profile.name}",
            file=sys.stderr,
        )
        return 1
    print(approval(profile))
    return 0


def _run_profile_override(args: argparse.Namespace) -> int:
    """Print the override configuration for the settings given and the config read on
    stdin.

    Nothing is printed to stdout unless the whole override was made, so a caller that
    redirects the output never keeps half of one. The decisions are
    `override_config.override_from`'s.
    """
    print(override_config.override_from(args.settings, sys.stdin.read()), end="")
    return 0


def _run_lock_subset(args: argparse.Namespace) -> int:
    """Write the subset of the committed feature lockfile that the override
    configuration resolves, beside the file `--out` names.

    The decisions are `feature_lockfile.materialize`'s; a feature the lock does
    not hold ends the command with its own refusal naming the feature, and
    nothing is written.
    """
    feature_lockfile.materialize(Path(args.union), Path(args.override), Path(args.out))
    return 0


# What the program sent to the container does with what it is given: plants each file
# of the kit and the guard at their own paths under a temporary tree shaped like the
# repository, then runs the guard from its planted file, which is where its bootstrap
# looks for the kit. The tree lives only for the run; the guard's exit status is this
# process's, whatever it is.
_GUARD_RUNNER_BODY = """\\
with tempfile.TemporaryDirectory(prefix="workspace-guard-") as _root:
    _tree = Path(_root)
    for _name, _text in _KIT.items():
        _path = _tree / _name
        _path.parent.mkdir(parents=True, exist_ok=True)
        _path.write_text(_text, encoding="utf-8")
    _planted = _tree / _GUARD
    _planted.parent.mkdir(parents=True, exist_ok=True)
    _planted.write_text(_GUARD_SOURCE, encoding="utf-8")
    sys.argv = [str(_planted), *sys.argv[1:]]
    runpy.run_path(str(_planted), run_name="__main__")
"""


def _container_guard_payload() -> str:
    """The program the container runs for `workspace-guard`, built from this checkout:
    one program that carries this checkout's whole `gd_kit` package and this checkout's
    copy of the workspace guard, plants them beside each other in a temporary tree
    shaped like the repository, and runs the guard from that file, where its bootstrap
    finds the kit the way it does beside every other file that carries it. What runs is
    this checkout's copy and this checkout's kit, not what the container was built
    with, and nothing is left in the container when the run ends.
    """
    root = repo.find_root(Path(__file__).resolve().parent)
    kit_source = root / "packages" / "gd-kit" / "src" / "gd_kit"
    kit = {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in sorted(kit_source.rglob("*.py"))
    }
    guard_path = Path(workspace_guard.__file__).resolve().relative_to(root)
    guard_source = Path(workspace_guard.__file__).read_text(encoding="utf-8")
    return "\n".join(
        [
            "import runpy, sys, tempfile",
            "from pathlib import Path",
            f"_KIT = {kit!r}",
            f"_GUARD = {str(guard_path)!r}",
            f"_GUARD_SOURCE = {guard_source!r}",
            _GUARD_RUNNER_BODY,
        ]
    )


def _run_workspace_guard(args: argparse.Namespace) -> int:
    """Run the guard in `--container`, from the program on stdin, and end with its
    status.

    The runner is `hostcreds.subprocess_runner`, read at call time so a test substitutes
    a fake there. What the guard printed is passed on as it came and the status is the
    guard's own, so the caller tells a finding (1) from a workspace that could not be
    looked at (2) and from docker failing to run it at all.

    Each setting of the guard that is set in this process is handed to it with `docker
    exec -e`, an empty one too, so the guard refuses it by name instead of using its
    default in silence. `workspace_guard.settings_to_hand_on` says which are set: this
    module reads no environment variable, and a test holds it to that.

    A `docker exec` that gave no answer within the runner's deadline is a workspace that
    could not be looked at: it ends with 2, and prints the runner's message, which names
    the command and the seconds, on stderr. The status 1 that every other error of the
    runner ends with would be read as work that exists nowhere else.
    """
    container = profile_state.DockerExec(
        ("docker",),
        args.container,
        args.user,
        hostcreds.subprocess_runner,
        environment=workspace_guard.settings_to_hand_on(),
    )
    try:
        done = container(
            ["python3", "-I", "-", args.workspace], _container_guard_payload()
        )
    except hostcreds.CommandTimedOutError as timed_out:
        print(timed_out, file=sys.stderr)
        return workspace_guard.EXIT_ERROR
    sys.stdout.write(done.stdout)
    sys.stderr.write(done.stderr)
    return done.returncode


class _Terminated(Exception):
    """The process was asked to end by a signal; `status` is what a shell shows for
    that."""

    def __init__(self, number: int) -> None:
        super().__init__(f"ended by {signal.Signals(number).name}")
        self.status = 128 + number


@contextmanager
def _ended_by_sigterm() -> Iterator[None]:
    """Make SIGTERM raise `_Terminated` in the block, and give the handler that was
    there back.

    A process that the default action of SIGTERM ends runs none of the `finally` blocks
    or context managers on its stack, so the files a command made are left behind.
    Raised as an exception, the signal unwinds the stack like any other failure, and
    `main` turns it into the exit status.
    """

    def end(number: int, frame: FrameType | None) -> None:
        raise _Terminated(number)

    previous = signal.signal(signal.SIGTERM, end)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _run_tool_resolve(args: argparse.Namespace) -> int:
    """Resolve `--ref` against the origin URL on stdin and print where its config is
    exported.

    The URL is read from standard input so that credentials in it are in no argument of
    this process or of git, and the decisions are `tool_ref.resolve`'s. Nothing is
    printed to stdout unless the whole export is there, so a caller that reads the lines
    never reads half an answer. The command ends on SIGTERM, which `timeout` sends when
    the resolve takes too long, through the same clean-up as a failure, so the
    credential file of a call is gone when the process is.
    """
    origin = tool_ref.read_origin(sys.stdin)
    with _ended_by_sigterm():
        resolution = tool_ref.resolve(
            args.ref, origin=origin, cache_dir=Path(args.cache_dir), dev=args.dev
        )
    print(tool_ref.render(resolution), end="")
    return 0


def _profile_row_values(row: profile_select.ProfileRow) -> tuple[str, ...]:
    """One row of the profile table: a field that does not apply is `-`."""
    return (
        row.profile or _NO_VALUE,
        row.state,
        row.engine or _NO_VALUE,
        row.container or _NO_VALUE,
        row.ref or _NO_VALUE,
        row.volumes or _NO_VALUE,
    )


def _print_refusals(rows: Sequence[profile_select.ProfileRow]) -> None:
    """The reasons the schema gives for each folder of `rows` whose name it refuses, one
    line for each, as `profiles/<name>: <problem>`.

    They go below the table, since a reason is a sentence that no column can carry, and
    each line names its folder so it is read apart from the row.
    """
    for row in rows:
        if isinstance(row, profile_select.RefusedProfileRow):
            for problem in row.problems:
                print(f"{profile_select.PROFILES_FOLDER}/{row.profile}: {problem}")


def _run_profile_list(args: argparse.Namespace) -> int:
    """List every profile with the state of its container, or one JSON object per row.

    A folder that holds a `profile.json` under a name the schema refuses is a row too,
    `name refused`, with the problems of the name: below the table in the table, and as
    `problems` in its JSON object. The profiles are read first, so an unusable
    `GD_PROFILES_DIR` fails before any engine is probed. The runner is
    `containers.subprocess_runner`, read from the module at call time so a hermetic test
    substitutes a fake there. The exit code is 1 when any engine failed to answer.
    """
    known = profile_select.known_profiles_from_environment()
    refused = profile_select.refused_profiles_from_environment()
    root = repo.find_root(Path.cwd())
    engines = containers.list_containers(
        root, args.local_context, runner=containers.subprocess_runner
    )
    rows = profile_select.profile_rows(known, refused, engines)
    if args.json:
        for row in rows:
            print(json.dumps(asdict(row)))
        return _report_container_probe_failures(engines)
    _print_aligned(
        ("PROFILE", "STATE", "ENGINE", "CONTAINER", "REF", "VOLUMES"),
        [_profile_row_values(row) for row in rows],
    )
    _print_refusals(rows)
    failed_count = sum(1 for engine in engines if engine.lookup_error is not None)
    total = sum(
        len(engine.containers) for engine in engines if engine.containers is not None
    )
    summary = (
        f"{len(known)} profile(s), {total} container(s) listed across {len(engines)} "
        "engine(s)"
    )
    if refused:
        summary += f", {len(refused)} with a refused name"
    if failed_count:
        summary += f", {failed_count} with probe errors"
    print(summary)
    return _report_container_probe_failures(engines)


def _run_instance_status(args: argparse.Namespace) -> int:
    """Print one instance's live state as a one-row table, or one JSON object."""
    root = repo.find_root(Path.cwd())
    row = instance_ops.state(root, args.name, runner=instance_ops.subprocess_runner)
    if args.json:
        print(json.dumps(asdict(row)))
    else:
        _print_instance_table([row], root)
    return _report_probe_failures([row])


def _run_instance_stop(args: argparse.Namespace) -> int:
    """Stop the instance and print `instance_ops.stop`'s completion message."""
    root = repo.find_root(Path.cwd())
    print(
        instance_ops.stop(
            root, args.name, region=args.region, runner=instance_ops.subprocess_runner
        )
    )
    return 0


def _run_instance_start(args: argparse.Namespace) -> int:
    """Start the instance and print `instance_ops.start`'s completion message."""
    root = repo.find_root(Path.cwd())
    print(
        instance_ops.start(
            root, args.name, region=args.region, runner=instance_ops.subprocess_runner
        )
    )
    return 0


def _run_instance_link(args: argparse.Namespace) -> int:
    """Record the instance id, refusing a malformed one before anything is written.

    The shape check is a usage error (exit code 2, this module's own
    `EXIT_USAGE_ERROR`): a malformed id names no instance AWS can address,
    so it is a malformed command, not a failed operation.
    """
    if _INSTANCE_ID_PATTERN.fullmatch(args.instance_id) is None:
        print(_INSTANCE_ID_MALFORMED_MESSAGE, file=sys.stderr)
        return EXIT_USAGE_ERROR
    root = repo.find_root(Path.cwd())
    print(instance_ops.link_id(root, args.name, args.instance_id))
    return 0


def _run_instance_cleanup(args: argparse.Namespace) -> int:
    """Tear down the instance's out-of-band state, printing each message."""
    root = repo.find_root(Path.cwd())
    for message in instance_ops.cleanup(
        root, args.name, region=args.region, runner=instance_ops.subprocess_runner
    ):
        print(message)
    return 0


def _run_instance_legacy_remove(args: argparse.Namespace) -> int:
    """Remove the instance's legacy store entry, printing the one line it reports."""
    root = repo.find_root(Path.cwd())
    removal = instance_ops.remove_legacy_entry(
        root,
        args.name,
        region=args.region,
        profile=args.profile,
        runner=instance_ops.subprocess_runner,
    )
    print(removal.report())
    return 0


def _run_engine_remove(args: argparse.Namespace) -> int:
    """Remove one SSH engine whole, printing each removal message verbatim.

    The engine-kind counterpart of `_run_instance_cleanup`, over
    `instance_ops.engine_remove`. `stop_forward` is passed explicitly --
    read from the `forwards` module at call time, the same seam discipline
    as the runner, because stopping a daemon means signalling a process
    group, which no runner-shaped fake can stand in for. Every refusal and
    every aggregated removal failure reaches this handler only as an
    `EngineRemoveError`, which `main` converts into exit 1.
    """
    root = repo.find_root(Path.cwd())
    for message in instance_ops.engine_remove(
        root,
        args.name,
        runner=instance_ops.subprocess_runner,
        stop_forward=forwards.stop_forward,
    ):
        print(message)
    return 0


def _run_lint_secrets(args: argparse.Namespace) -> int:
    """Scan staged content or a commit range under the current repository root.

    `args.range` is `None` unless `--range <a>..<b>` was given (mutually
    exclusive with `--staged` at the parser level -- AC-FUNC-007), in which
    case range mode runs instead of staged mode. Either mode's exit code
    is the same rule: 1 if anything was found, 0 otherwise.
    """
    root = repo.find_root(Path.cwd())
    if args.range is not None:
        range_report = scan_range(root, args.range)
        print(render_range_report(range_report))
        return 1 if range_report.findings else 0
    report = run_staged_scan(root)
    print(render_lint_report(report))
    return 1 if report.findings else 0


def _run_hooks_pre_push(args: argparse.Namespace) -> int:
    """Scan every range derived from stdin; exits 1 if any range found something.

    `sys.stdin.read()` is git's own pre-push hook contract (see the module
    docstring): one push can name several refs, and `ranges_from_push_refs`
    already orders and filters them, so this only has to scan whatever
    ranges it returns.
    """
    root = repo.find_root(Path.cwd())
    ranges = ranges_from_push_refs(sys.stdin.read(), root)
    found_anything = False
    for revision_range in ranges:
        range_report = scan_range(root, revision_range)
        print(render_range_report(range_report))
        found_anything = found_anything or bool(range_report.findings)
    return 1 if found_anything else 0


def _print_address_block(root: Path, name: str) -> None:
    """The statically derivable half of `name`'s Section 9 addressing block, one line
    each.

    The block is kind-specific, keyed on `instances.read_kind`: an EC2
    instance prints exactly the five rows it prints (Terragrunt
    directory, state key, docker context, certificate directory; every line
    the existing consumers pin; the Parameter Store prefix row is gone with
    the shell.env store it addressed, whose readers were the publish and the
    container environment entry), an SSH
    engine prints `ENGINE_`-prefixed lines from its manifest instead of the
    Terragrunt/state rows that do not exist for it, and the
    azure and gcp kinds print the Terragrunt/docker-context/certificate
    rows without the state-key row -- their
    deployment state lives behind their own cloud layer and their tunnels
    carry no SSM material, so that derivation names nothing either
    kind addresses.
    The `ENGINE_` prefix is what lets the shell export loop consume the
    block unchanged: it exports every `KEY=value` line generically, so the
    new keys need no shell change.

    `forwarded_port` is deliberately excluded: it needs a real docker
    context (AC-FUNC-009 names only "the statically derivable half"), and
    this entry point's own suite runs with no docker, no AWS and no network
    (AC-TEST-004).
    """
    kind = instances.read_kind(root, name)
    if kind == instances.ENGINE_KIND_SSH:
        values = instances.engine_manifest(root, name)
        print(f"INSTANCE={name}")
        print(f"KIND={kind}")
        print(f"DOCKER_CONTEXT={instances.docker_context(root, name)}")
        print(f"CERTS_DIR={instances.certs_dir(name)}")
        print(f"ENGINE_HOST={values['host']}")
        print(f"ENGINE_PORT={values['port']}")
        print(f"ENGINE_USER={values['user']}")
        print(f"ENGINE_DOCKER_ADDR={values['docker_addr']}")
        print(f"ENGINE_ENDPOINT={instances.engine_endpoint(root, name)}")
        return
    if kind in (instances.ENGINE_KIND_AZURE, instances.ENGINE_KIND_GCP):
        # The identical five-key shape both Terragrunt-managed,
        # no-Parameter-Store kinds print: their deployment state lives
        # behind their own cloud layer and their tunnel carries no SSM
        # material, so the state-key and Parameter Store rows name nothing
        # either kind addresses.
        print(f"INSTANCE={name}")
        print(f"KIND={kind}")
        print(f"TERRAGRUNT_DIR={instances.terragrunt_dir(root, name)}")
        print(f"DOCKER_CONTEXT={instances.docker_context(root, name)}")
        print(f"CERTS_DIR={instances.certs_dir(name)}")
        return
    print(f"INSTANCE={name}")
    print(f"TERRAGRUNT_DIR={instances.terragrunt_dir(root, name)}")
    print(f"STATE_KEY={instances.state_key(name)}")
    print(f"DOCKER_CONTEXT={instances.docker_context(root, name)}")
    print(f"CERTS_DIR={instances.certs_dir(name)}")


def _run_resolve_instance(args: argparse.Namespace) -> int:
    """Resolve an instance under the current repository root and print its addressing
    block.

    `resolution.warning`, when set (the local-backend edge case, spec
    Section 4.1.1), is printed to stderr regardless of outcome; nothing is
    printed to stdout when `resolution.instance` is `None`, since there is
    no address block to derive without a resolved name.
    """
    root = repo.find_root(Path.cwd())
    resolution = instances.resolve(root, local_backend_active=args.local_backend_active)
    if resolution.warning is not None:
        print(resolution.warning, file=sys.stderr)
    if resolution.instance is None:
        return 0
    _print_address_block(root, resolution.instance)
    return 0


# ---------------------------------------------------------------------------
# hostcreds: creds-init, shell-block and the profile commands, the CLI half of
# 'make creds-init PROFILE=<name>', 'make push-creds PROFILE=<name>' and the postCreate
# startup-block render, around devcontainer_config.hostcreds (which owns the resolvers
# and the renderers used here) and the engine of profile_push and profile_verify.
# ---------------------------------------------------------------------------


def _keychain_specs(profile: Profile) -> tuple[hostcreds.CredentialSpec, ...]:
    """The keychain secrets `profile` declares, as the push reads them.

    The service of a secret is the one `hostcreds.specs_from_profile` gives it, so
    `creds-init` stores each item under the name the push looks for it by.

    Raises:
        hostcreds.HostCredsError: the profile's secrets cannot be read as credentials.
    """
    return tuple(
        spec
        for spec in hostcreds.specs_from_profile(profile, repo.PROJECT_NAME)
        if spec.source == hostcreds.SOURCE_KEYCHAIN
    )


class _KeychainItem(enum.Enum):
    """What one read of a keychain item answered."""

    PRESENT = enum.auto()  # it holds a password
    EMPTY = enum.auto()  # it exists, and its password is empty
    MISSING = enum.auto()  # it is not there


class _KeychainReadFailed(Exception):
    """A read of a keychain item ended in a status that says nothing of whether it is
    there."""

    def __init__(self, name: str, status: int) -> None:
        super().__init__(name, status)
        self.name = name
        self.status = status


def _keychain_item(
    spec: hostcreds.CredentialSpec, runner: hostcreds.Runner
) -> _KeychainItem:
    """What `spec`'s keychain item holds: a password, an empty password, or nothing.

    The probe argv is `hostcreds.keychain_find_argv`'s -- the same builder
    `resolve_keychain` uses -- so the probe can never address a different
    item than the push-time resolution would read. Exit 0 with a value is a
    password and exit 0 with none is an empty one (the resolver refuses empty
    values, so an item with one is no more resolvable than an absent one);
    only the item-not-found status is "missing".

    Raises:
        _KeychainReadFailed: any other status. The store that follows a probe
            updates an item that exists, so a read that failed for a reason
            other than absence must never be taken for it.
    """
    result = runner(hostcreds.keychain_find_argv(spec), None)
    if result.returncode == 0:
        if hostcreds.value_of_output(result.stdout):
            return _KeychainItem.PRESENT
        return _KeychainItem.EMPTY
    if result.returncode == hostcreds.KEYCHAIN_ITEM_NOT_FOUND_STATUS:
        return _KeychainItem.MISSING
    raise _KeychainReadFailed(spec.name, result.returncode)


def _keychain_read_failed_message(name: str, status: int, again: str) -> str:
    """What creds-init says when the keychain would not say whether an item is there.

    The status and the name only: what `security` printed can echo the tokens of a
    command.
    """
    return (
        f"ERROR: reading {name} from the keychain failed (status {status})\n"
        "The keychain would not say whether the item is there (a locked keychain or an "
        "access prompt that was denied can do that), so nothing was stored over it, "
        "and what security printed is not repeated here.\n"
        f"Unlock the keychain or allow the access, then re-run '{again}'."
    )


def _stored_but_not_read_back_message(name: str, status: int, again: str) -> str:
    """What creds-init says when it stored a secret and the read that checks the store
    failed.

    The value is in the keychain, so the message says so, and that the run could not
    confirm it. Reading the item again finds it present, which is why the way on is to
    re-run. The status and the name only, as `_keychain_read_failed_message` does.
    """
    return (
        f"ERROR: {name} was stored, but reading it back from the keychain failed "
        f"(status {status})\n"
        "The keychain would not answer the read that checks the store (a locked "
        "keychain or an access prompt that was denied can do that), so the value is in "
        "the keychain and the run could not confirm it, and what security printed is "
        "not repeated here.\n"
        f"Unlock the keychain or allow the access, then re-run '{again}': it reads "
        f"{name} as "
        "present."
    )


def _empty_item_under_another_account_message(
    spec: hostcreds.CredentialSpec, again: str
) -> str:
    """What creds-init says when it stored a secret and a read still finds an empty
    password.

    The profile names no account, so the read finds the item by its service alone, and
    the store writes the secret's own name as the account. An empty item under another
    account is found by the read and not updated by the store, which added a second item
    beside it.
    """
    service = shlex.quote(spec.labels[hostcreds.KEYCHAIN_SERVICE_LABEL])
    return (
        f"ERROR: {spec.name} was stored, but the keychain still answers with an empty "
        "password\n"
        "The profile names no account for it, so the item is found by its service "
        f"alone, and an item under another account than '{spec.name}', the account the "
        "store writes, holds the empty password. The update reaches only the account "
        f"'{spec.name}', so that item is still there.\n"
        f"'security find-generic-password -s {service}' asks as the read did, without "
        "the password, so it prints the attributes of the item the read found, its "
        "account among them. Remove that item with 'security delete-generic-password "
        f"-s {service} -a <that account>', then re-run '{again}'."
    )


def _not_readable_after_store_message(
    spec: hostcreds.CredentialSpec, after: _KeychainItem, again: str
) -> str:
    """What creds-init says when it stored a secret and the read that follows does not
    find it.

    An empty password after the store, for a profile that names no account, is the empty
    item of another account (`_empty_item_under_another_account_message`); any other
    answer is a store that did not persist.
    """
    if (
        after is _KeychainItem.EMPTY
        and hostcreds.KEYCHAIN_ACCOUNT_LABEL not in spec.labels
    ):
        return _empty_item_under_another_account_message(spec, again)
    service = spec.labels[hostcreds.KEYCHAIN_SERVICE_LABEL]
    return (
        f"ERROR: {spec.name} was stored, but probing it afterwards found no value\n"
        f"Run 'security find-generic-password -w -s {service}' "
        "by hand to see why the item is not readable back, then retry."
    )


def _security_command_quoted(token: str) -> str:
    """`token` quoted for `security -i`'s command reader.

    The interactive reader splits the command line itself; a double-quoted
    word with backslash-escaped backslashes and quotes carries spaces and
    quotes without a space splitting it into two arguments. It cannot
    carry a newline: the reader is line-oriented, so a newline ends the
    command no matter how it is quoted -- which is why values are rejected
    before this helper composes the document (`_newline_value_message`).
    Labels were already validated to carry no newline or quote when the
    profile loaded, but they are quoted with the same helper so a space
    inside a service label cannot split the command.
    """
    escaped = token.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


# `security add-generic-password -U`: "Update item if it already exists (if omitted, the
# item cannot already exist)". The store runs only for an item the probe found missing
# or empty, and an item whose password is empty exists, so without the flag the keychain
# refuses it as a duplicate. The flag is given for that state alone (decision D32): an
# item that is missing is added, so that the keychain refuses to replace one the probe
# did not see.
_KEYCHAIN_UPDATE_FLAG = "-U"


def _store_keychain_item(
    spec: hostcreds.CredentialSpec,
    value: str,
    runner: hostcreds.Runner,
    *,
    update: bool,
) -> CompletedProcess[str]:
    """Store `value` as `spec`'s keychain item, the whole command on stdin.

    With `update` the command updates an item that exists (`-U`), which is the state of
    an item whose password is empty: the keychain would refuse to add it again. Without
    it the command adds an item the probe found missing, and the keychain refuses to
    replace one that appeared since, so it never overwrites what the probe did not see.

    The value rides the `security -i` stdin document, never argv: `argv` is
    exactly `['security', '-i']`, so the process table never carries the
    value -- the argv discipline hostcreds.py documents, applied to the
    write side. The account is always present -- the profile's when it
    set one, the credential's own NAME as the stable default otherwise --
    because `add-generic-password` without `-a` fails on current macOS,
    and because the probe (`hostcreds.keychain_find_argv`) must address
    the item by the same service the store wrote. The completed process is
    returned so the caller decides what a non-zero exit means rather than
    this helper exiting for it.
    """
    words = [
        "add-generic-password",
        *([_KEYCHAIN_UPDATE_FLAG] if update else []),
        "-s",
        _security_command_quoted(spec.labels[hostcreds.KEYCHAIN_SERVICE_LABEL]),
        "-a",
        _security_command_quoted(
            spec.labels.get(hostcreds.KEYCHAIN_ACCOUNT_LABEL, spec.name)
        ),
        "-w",
        _security_command_quoted(value),
    ]
    return runner([hostcreds.SECURITY_EXECUTABLE, "-i"], " ".join(words) + "\n")


def _prompt_for_credential(spec: hostcreds.CredentialSpec) -> str:
    """One getpass prompt for `spec`; the prompt names the credential and its
    service label, never a value.

    Called through the module's `getpass` attribute (resolved at call time,
    not import time) so a test substitutes a stub without patching the
    stdlib globally.
    """
    service = spec.labels[hostcreds.KEYCHAIN_SERVICE_LABEL]
    return getpass.getpass(f"Value for {spec.name} (keychain item '{service}'): ")


def _run_creds_init(args: argparse.Namespace) -> int:
    """Probe, prompt for and store every missing keychain secret the profile declares.

    The runner is `hostcreds.subprocess_runner`, read from the module at
    call time so a hermetic test substitutes a fake there. Exit 0 only when
    every keychain spec's item exists at the end: each store is followed by
    a re-probe, and a probe that still reports missing fails the run, as does
    one that cannot read (the message says the value was stored). Only
    names are ever reported -- stored and already-present -- never a value.
    A value carrying a newline or carriage return is refused before the
    `security -i` document is composed, on the --stdin path and the prompt
    path alike: the reader is line-oriented, so a newline would split the
    document and execute the remainder of the value as a second command.
    """
    profile = load_profile(args.profile_file)
    specs = _keychain_specs(profile)
    again = hostcreds.make_command("creds-init", profile.name)

    stdin_name: str | None = None
    stdin_value: str | None = None
    if args.stdin is not None:
        if not any(spec.name == args.stdin for spec in specs):
            print(
                f"ERROR: --stdin names {args.stdin!r}, which the profile does not "
                "declare "
                "as a keychain secret\n"
                "Only a secret in the profile's secrets section can be stored this "
                "way; an exported AWS session resolves at push time.\n"
                "Check the name against the profile, then retry.",
                file=sys.stderr,
            )
            return EXIT_USAGE_ERROR
        stdin_name = args.stdin
        stdin_value = hostcreds.value_of_output(sys.stdin.read())
        if not stdin_value:
            print(
                f"ERROR: the value read on stdin for {args.stdin} is empty\n"
                "An empty value is never a credential. Supply a non-empty "
                "value on stdin, then retry.",
                file=sys.stderr,
            )
            return EXIT_USAGE_ERROR
        if "\n" in stdin_value or "\r" in stdin_value:
            print(_newline_value_message(args.stdin), file=sys.stderr)
            return EXIT_USAGE_ERROR

    runner = hostcreds.subprocess_runner
    stored: list[str] = []
    present: list[str] = []
    try:
        for spec in specs:
            found = _keychain_item(spec, runner)
            if found is _KeychainItem.PRESENT:
                present.append(spec.name)
                continue
            if spec.name == stdin_name:
                value = stdin_value
            else:
                value = _prompt_for_credential(spec)
            if not value:
                print(
                    f"ERROR: an empty value was given for {spec.name}; nothing was "
                    "stored\n"
                    f"Re-run '{again}' and enter a non-empty value, then retry.",
                    file=sys.stderr,
                )
                return 1
            if "\n" in value or "\r" in value:
                print(_newline_value_message(spec.name), file=sys.stderr)
                return 1
            result = _store_keychain_item(
                spec, value, runner, update=found is _KeychainItem.EMPTY
            )
            if result.returncode != 0:
                print(
                    f"ERROR: storing {spec.name} in the keychain failed\n"
                    f"'security -i' exited with status {result.returncode}; its "
                    "output is not repeated here because it can echo command "
                    "tokens, value fragments included.\n"
                    "Run 'security -i' by hand to reproduce the failure, then "
                    f"re-run '{again}' and re-enter the value.",
                    file=sys.stderr,
                )
                return 1
            try:
                after = _keychain_item(spec, runner)
            except _KeychainReadFailed as unconfirmed:
                print(
                    _stored_but_not_read_back_message(
                        spec.name, unconfirmed.status, again
                    ),
                    file=sys.stderr,
                )
                return 1
            if after is not _KeychainItem.PRESENT:
                print(
                    _not_readable_after_store_message(spec, after, again),
                    file=sys.stderr,
                )
                return 1
            stored.append(spec.name)
    except _KeychainReadFailed as failed:
        print(
            _keychain_read_failed_message(failed.name, failed.status, again),
            file=sys.stderr,
        )
        return 1

    if stored:
        print(f"stored: {', '.join(stored)}")
    if present:
        print(f"already present: {', '.join(present)}")
    if not stored and not present:
        print("no keychain credentials named by the profile")
    return 0


def _run_ci_git_credentials(args: argparse.Namespace) -> int:
    """Sign git in for the profile's accounts from the token on stdin, and print only
    where.

    The runner is `hostcreds.subprocess_runner`, read at call time so a test substitutes
    a fake there. What went wrong is `ci_signin.SignInError`, which `main` prints; it
    never holds the token.
    """
    profile = load_profile(args.profile_file)
    done = ci_signin.sign_in_this_runner(
        profile, sys.stdin, hostcreds.subprocess_runner
    )
    print(f"signed git in at {done.path} for {', '.join(done.usernames)}")
    return 0


def _profile_and_container(
    args: argparse.Namespace,
) -> tuple[Profile, Path, profile_state.DockerExec, Path]:
    """The profile in `--profile-file`, its folder, the provider templates of this
    checkout, and the container `--container` reached as `--user`.

    The runner is `hostcreds.subprocess_runner`, read at call time so a test substitutes
    a fake there, and it is what reaches both the container (`docker exec -i`) and this
    machine.

    Raises:
        gd_kit.profile.ProfileError: the file is not a valid profile.
        repo.RepoError: this is not run in a checkout.
    """
    profile = load_profile(args.profile_file)
    root = repo.find_root(Path.cwd())
    templates = profile_push.provider_templates_dir(root)
    profile_dir = Path(args.profile_file).resolve().parent
    container = profile_state.DockerExec(
        ("docker",), args.container, args.user, hostcreds.subprocess_runner
    )
    return profile, templates, container, profile_dir


def _run_profile_push(args: argparse.Namespace) -> int:
    """Push the profile into the container and print what was written, removed and
    run, by name."""
    profile, templates, container, profile_dir = _profile_and_container(args)
    report = profile_push.push(
        profile,
        templates_dir=templates,
        keychain_project=repo.PROJECT_NAME,
        container=container,
        mac=hostcreds.subprocess_runner,
        profile_dir=profile_dir,
        workspace=repo.container_workspace(repo.find_root(Path.cwd())),
    )
    for line in report.lines():
        print(line)
    print(report.closing(profile.name))
    return 0


def _run_profile_verify(args: argparse.Namespace) -> int:
    """Check the container against the profile: a pass on stdout, a failure on stderr,
    exit 1.

    After the count of failures it says what to run, one command for the items a push
    fixes and another for the items only a rebuild does, so the script that runs this
    adds none of its own.
    """
    profile, templates, container, profile_dir = _profile_and_container(args)
    report = profile_verify.verify(
        profile, templates_dir=templates, container=container, profile_dir=profile_dir
    )
    for line in report.passed_lines():
        print(line)
    for line in report.failed_lines():
        print(line, file=sys.stderr)
    if report.ok:
        return 0
    failed = len(report.findings)
    print(f"{failed} {'check' if failed == 1 else 'checks'} failed", file=sys.stderr)
    for line in report.remedy_lines(profile.name):
        print(line, file=sys.stderr)
    return 1


def _run_profile_diff(args: argparse.Namespace) -> int:
    """Print what a push would change, by section and name, and change nothing."""
    profile, templates, container, profile_dir = _profile_and_container(args)
    difference = profile_push.diff_profile(
        profile, templates_dir=templates, container=container, profile_dir=profile_dir
    )
    for line in profile_push.diff_lines(profile.name, difference):
        print(line)
    return 0


_PROFILE_HANDLERS = {
    "profile-push": _run_profile_push,
    "profile-verify": _run_profile_verify,
    "profile-diff": _run_profile_diff,
}


def _run_shell_block(args: argparse.Namespace) -> int:
    """Print the deterministic hostcreds startup block; no arguments.

    What `.devcontainer/.devcontainer.postcreate.sh` renders once and
    appends, marker-guarded, to both ~/.bashrc and ~/.zshenv: the block is
    shell-agnostic, so one render serves both files. Written with
    `sys.stdout.write` rather than `print` because the rendered block
    already ends in exactly one newline.
    """
    sys.stdout.write(hostcreds.render_startup_block())
    return 0


_SECRETS_VAULT_DESCRIPTION = """\
Print the azure Key Vault name one instance's address record has.

The one reader of the record's vault name that the shell entry points
consume: push-secrets.sh publishes the configuration payload there, and
container.sh's staleness probe compares against it. The record is written
by the deploy, so a missing record -- or one whose vault name has not been
written yet -- fails naming `make instance-deploy` as the remedy, the same
refusal every other accessor on that record raises.
"""


def _run_secrets_vault(args: argparse.Namespace) -> int:
    """Print `instances.engine_vault_name`'s answer, one line, nothing else."""
    root = repo.find_root(Path.cwd())
    print(instances.engine_vault_name(root, args.name))
    return 0


_GCP_ZONE_DESCRIPTION = """Print the gcp zone one instance's address record names.

The one reader of the record's zone that the shell entry points consume:
the connect-start dispatch routes it into the forwards opener's --zone
flag, the one distinguishing flag of the iap form. The record is written
by the deploy, so a missing record -- or one whose zone has not been
written yet -- fails naming `make instance-deploy` as the remedy, the same
refusal every other accessor on that record raises.
"""


def _run_gcp_zone(args: argparse.Namespace) -> int:
    """Print `instances.gcp_zone`'s answer, one line, nothing else."""
    root = repo.find_root(Path.cwd())
    print(instances.gcp_zone(root, args.name))
    return 0


_GCP_PROJECT_DESCRIPTION = """\
Print the gcp project id one instance's address record names.

The one reader of the record's project id that the shell entry points
consume: the certificate publication, the state-store bootstrap and the
staleness probe all pass it to gcloud's `--project` flag, so the store they
address and the store the deploy recorded can never diverge. The record is
written by the deploy, so a missing record -- or one whose project id has
not been written yet -- fails naming `make instance-deploy` as the remedy,
the same refusal every other accessor on that record raises.
"""


def _run_gcp_project_id(args: argparse.Namespace) -> int:
    """Print `instances.gcp_project_id`'s answer, one line, nothing else."""
    root = repo.find_root(Path.cwd())
    print(instances.gcp_project_id(root, args.name))
    return 0


_GCP_SECRETS_PREFIX_DESCRIPTION = """\
Print the Secret Manager prefix one instance's record names.

The one reader of the record's secrets prefix that the shell entry
points consume: push-secrets.sh composes the `<prefix>-shell-env` id
from it, the same prefix the certificate publication and the VM's
startup script fetch under. The prefix is the
sanitized instance name the deploy minted, and the accessor refuses a
value that does not round-trip through the sanitizer unchanged, naming
the deploy that rewrites the record.
"""


def _run_gcp_secrets_prefix(args: argparse.Namespace) -> int:
    """Print `instances.gcp_secrets_prefix`'s answer, one line, nothing else."""
    root = repo.find_root(Path.cwd())
    print(instances.gcp_secrets_prefix(root, args.name))
    return 0


_GCP_APPLIED_CHECKSUM_DESCRIPTION = """\
Wait for one gcp VM to apply the published TLS material.

The bounded apply wait `make cert-install` runs after rebooting a gcp VM:
GCP has no run-command channel, so the material is applied by the VM's own
startup script at the next boot -- it fetches the secrets, applies them on
drift, restarts the daemon and rewrites the `general-dev/tls-checksum`
guest attribute -- and this poll ends only when the attribute says the
applied material is the published one. The engine address record names the
VM and the secrets prefix, and the poll itself is
`transport_gcp.wait_applied_checksum` -- the one home of the comparison --
bounded by GCP_MATERIAL_APPLY_TIMEOUT.
"""


def _run_gcp_applied_checksum(args: argparse.Namespace) -> int:
    """Poll the record's VM until its applied checksum matches the published one.

    The record is read through `instances.engine_address` (a missing or
    half-written record fails naming the deploy that rewrites it), and the
    poll runs through `transport_gcp.wait_applied_checksum` on the
    production runner. Everything it waits for is an answer the platform
    or the VM gives, so this handler prints only the confirmed outcome.
    """
    root = repo.find_root(Path.cwd())
    record = instances.engine_address(root, args.name)
    transport_gcp.wait_applied_checksum(
        record, instance_ops.subprocess_runner, instance=args.name
    )
    print(f"{args.name}: the VM's applied TLS material matches the published checksum.")
    return 0


_AZURE_WAIT_AGENT_DESCRIPTION = """Wait for one azure instance's VM to become drivable.

The bounded readiness poll `make cert-install` runs before the install arm
touches the VM: a freshly started VM's agent answers before the platform
has finished reporting it running, and an install issued too early fails
on a daemon that does not exist yet. The engine address record names the
VM (`resource_group` and `vm_name`, written by the deploy), and the poll
itself is `transport_azure.wait_agent_ready` -- the one home of the
instance-view reads -- bounded by AZURE_AGENT_READY_TIMEOUT.
"""


def _run_azure_wait_agent(args: argparse.Namespace) -> int:
    """Poll the record's VM until it reports running with its VM agent Ready.

    The record is read through `instances.engine_address` (a missing or
    half-written record fails naming the deploy that rewrites it), and the
    poll runs through `transport_azure.wait_agent_ready` on the production
    runner. Everything it waits for is an answer the platform gives, so
    this handler prints only the confirmed outcome.
    """
    root = repo.find_root(Path.cwd())
    address = instances.engine_address(root, args.name)
    resource_group = address.get("resource_group")
    vm_name = address.get("vm_name")
    if (
        not isinstance(resource_group, str)
        or not resource_group
        or not isinstance(vm_name, str)
        or not vm_name
    ):
        raise instances.EngineAddressError(
            f"ERROR: the engine address record for instance {args.name!r} carries no "
            "usable 'resource_group'/'vm_name' pair\n"
            "The readiness poll reads both from "
            f"{instances.engine_address_path(args.name)}.\n"
            f"Redeploy to write it: make instance-deploy INSTANCE={args.name}"
        )
    transport_azure.wait_agent_ready(
        resource_group, vm_name, transport.subprocess_command_runner
    )
    print(f"{args.name}: VM running and its VM agent reports Ready.")
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    """Parse `argv`, run the selected command, and exit the process.

    This module's one public console entry point (AC-FUNC-006), and the only `sys.exit`
    site on the `devcontainer_config` command path: every command handler raises
    `SecretScanError`, `repo.RepoError`, `GitHooksError`, `instances.InstancesError`,
    `instance_ops.InstanceOpsError`, `hostcreds.HostCredsError`,
    `profile_select.ProfileSelectError`, `override_config.OverrideConfigError`,
    `tool_ref.ToolRefError`, `feature_lockfile.LockfileError`,
    `profile_init.ProfileInitError`,
    `profile_ready.ReadinessError`, `profile_push.PushError`,
    `profile_state.CollectError`, `ci_signin.SignInError` or
    `gd_kit.profile.ProfileError` on a real failure instead of exiting itself, and this
    is where that exception becomes an exit code -- printed with an `ERROR:` prefix to
    stderr, never a stack trace.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        exit_code = args.handler(args)
    except (
        SecretScanError,
        repo.RepoError,
        GitHooksError,
        instances.InstancesError,
        instance_ops.InstanceOpsError,
        hostcreds.HostCredsError,
        profile_select.ProfileSelectError,
        profile_init.ProfileInitError,
        profile_ready.ReadinessError,
        override_config.OverrideConfigError,
        tool_ref.ToolRefError,
        feature_lockfile.LockfileError,
        ProfileError,
        transport_azure.RelayTransportError,
        transport_gcp.GCPTransportError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        exit_code = 1
    except (
        profile_push.PushError,
        profile_state.CollectError,
        ci_signin.SignInError,
    ) as exc:
        # These name an item or a container and carry no prefix of their own.
        print(f"ERROR: {exc}", file=sys.stderr)
        exit_code = 1
    except _Terminated as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        exit_code = exc.status
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
