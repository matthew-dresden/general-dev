"""Observe a container: the state a profile push compares itself with, as names.

`collect` runs one script in the container and turns its answer into a
`gd_kit.profile.state.State`: the names of the secrets and the AWS sessions in
`~/.hostcreds`, of the accounts in `~/.git-credentials` and in `hosts.yml`, the account
each scope commits as, the managed files that exist, and the bundles and the ref that
the container's environment records. The script is sent on stdin (`sh -s`), so the copy
in this checkout is the one that runs and nothing has to be installed in the container.
It prints a name for each thing and never a value: it reads the user part out of a
`github.com` credential line and the account name out of `hosts.yml` in the container,
and the rest of those files stays there.

The environment records what a container was built with in two variables, and each is
read with `printenv`, which tells a variable that is set and empty from one that is not
set. That difference is the bundles' three states: a set, none (`DEVCONTAINER_BUNDLES`
is there and empty) and not recorded (it is not there, as in a container built before
bundles were recorded), which the state holds as None and never as a guess. A bundle
name that is not in the vocabulary is held as `UNRECOGNIZED`, since the record is read
out of the container like every name. The ref is held as text and compared, and no
report prints it; an unset variable and an empty one both mean no ref.

A user part is not always a name: a credential line a person or another tool wrote can
hold a token there (`https://<token>:x-oauth-basic@github.com`), and so can a key of
`hosts.yml`, where the account's name is. So `collect` keeps the name of an account, in
either file, only when it is a GitHub user name and holds `UNRECOGNIZED` in the place
of any other, before a diff, a verify report or a message can print it. A token in that
place is read into this process, as any answer of the container is, and goes no further.

A line for any other host is not read at all. The profile's accounts are GitHub
accounts, and a token of another service can fit the user-name grammar that `collect`
tests a user part with (a GitLab access token is 26 characters of letters, digits and
one hyphen), so the test cannot be what keeps it out of a report. A GitHub token is at
least 40 characters and the grammar allows 39, so a token on a `github.com` line is the
one shape the test does catch.

Two things are not a name and are compared instead of read. The Claude provider is found
by asking the container whether the managed settings are byte for byte the render for
the profile's own provider (`cmp` with the render on stdin): a file that differs is a
changed provider, and no stamp is kept beside it. The identity files hold no secret, so
`profile-identity` is read and parsed here: each organization's route, and the default
account, which is the account whose `[user]` section the file starts with.

The seam to the container is `ContainerRunner`, a command run inside it with a stdin and
an optional `root`. `DockerExec` is the production one, `docker exec -i` of one
container, and every test fakes the runner. This module owns the seam and the small path
script the push and the checks share (`TARGET_PRELUDE`), since it is the lowest layer
that talks to the container.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Protocol

from gd_kit.launch import CompletedProcess
from gd_kit.profile.bundles import BUNDLES, BUNDLES_ENV, TOOL_REF_ENV
from gd_kit.profile.fields import github_username_problem
from gd_kit.profile.model import Profile
from gd_kit.profile.render_agents import CLAUDE_SETTINGS_PATH
from gd_kit.profile.render_aws import AWS_CONFIG_PATH
from gd_kit.profile.render_git import (
    CREDENTIAL_CONFIG_PATH,
    CREDENTIALS_PATH,
    GITHUB_HOST,
    IDENTITY_PATH,
    account_identity_path,
    render_identity,
)
from gd_kit.profile.state import (
    DEFAULT_IDENTITY_SCOPE,
    GH_HOSTS_PATH,
    TOOL_ENTRY,
    State,
)

from devcontainer_config import hostcreds

ROOT_USER = "root"

# What a state holds in place of a name it cannot read: a provider whose managed
# settings are not the render for the profile's own provider, and a default identity
# that no account's `[user]` section starts the identity file with. It is not a provider
# or an account name.
DIFFERS = "(differs)"

# What a state holds in place of the name of a git or `gh` account that is not a GitHub
# user name, which may be a token. It is the name of no account, and every such name is
# the one entry.
UNRECOGNIZED = "(unrecognized)"

# The start of a path of the container: an absolute path is that path and any other is
# relative to the home folder. The first argument of every script that names a file is
# such a path.
TARGET_PRELUDE = 'case "$1" in /*) target="$1" ;; *) target="$HOME/$1" ;; esac'

_IDENTITY_FOLDER, _, _ = IDENTITY_PATH.rpartition("/")
# `.config/git/identity-`: what a path of an account's identity file starts with, taken
# from the one place that names one, and the pattern of all of them.
IDENTITY_FILE_PREFIX = account_identity_path("x").removesuffix("x")
_IDENTITY_GLOB = IDENTITY_FILE_PREFIX + "*"

# Where the copy of a profile's setup script lands, home-relative like every managed
# file, and the same for every profile, so the state can name it and a push of a profile
# that names none removes it. The push writes it, runs it, and removes it; the collector
# only says whether it is there.
SETUP_CONTAINER_PATH = ".config/devcontainer/profile-setup.sh"

# The files whose existence is part of a state, relative to the home folder. The managed
# settings are the one absolute path and the collector asks for it by its own word.
_MANAGED_FILES = (
    CREDENTIALS_PATH,
    CREDENTIAL_CONFIG_PATH,
    IDENTITY_PATH,
    GH_HOSTS_PATH,
    AWS_CONFIG_PATH,
)

# Prints `gh-account <name>` for each account under `users:` of `github.com` in a
# `hosts.yml`, and `gh-active <name>` for the account `gh` uses, and nothing else: the
# token lines of the file are never matched. It reads the shape by indentation, so it
# does not depend on how many spaces `gh` indents with, and it holds no single quote, so
# it can sit inside one in `sh`.
GH_HOSTS_AWK = (
    r"""
function indent(line) { match(line, /^ */); return RLENGTH }
/^[ \t]*(#|$)/ { next }
{
  depth = indent($0)
  key = $0
  sub(/^ */, "", key)
  sub(/:.*$/, "", key)
}
depth == 0 { host = (key == "github.com"); users = 0; """
    # The two literals are one text: the second starts in the middle of the line above.
    r"""child = -1; account_depth = -1; next }
!host { next }
child < 0 { child = depth }
depth == child {
  users = (key == "users")
  account_depth = -1
  if (key == "user") {
    value = $0
    sub(/^[^:]*:[ \t]*/, "", value)
    print "gh-active " value
  }
  next
}
users && depth > child {
  if (account_depth < 0) account_depth = depth
  if (depth == account_depth) print "gh-account " key
}
"""
)

_COLLECT_TEMPLATE = (
    r"""set -u
settings="$1"
prefix="$2"
bundles_name="$3"
tool_ref_name="$4"
for relative in @FILES@; do
  if [ -e "$HOME/$relative" ]; then printf 'file %s\n' "$relative"; fi
done
for path in "$HOME"/@IDENTITY_GLOB@; do
  if [ -e "$path" ]; then printf 'file @IDENTITY_FOLDER@/%s\n' "${path##*/}"; fi
done
if [ -e "$HOME/@SETUP@" ]; then printf 'setup-file\n'; fi
if [ -e "$settings" ]; then printf 'settings\n'; fi
for path in "$HOME"/@STORE@/*@SUFFIX@; do
  [ -e "$path" ] || continue
  name="${path##*/}"
  name="${name%@SUFFIX@}"
  case "$name" in
    "$prefix"*) printf 'aws-export %s\n' "${name#"$prefix"}" ;;
    *) printf 'secret %s\n' "$name" ;;
  esac
done
if [ -f "$HOME/@CREDENTIALS@" ]; then
  sed -n 's#^https://\([^:]*\):[^@]*[@]@GITHUB_HOST@\(/.*\)\{0,1\}$#git-account \1#p' \
    "$HOME/@CREDENTIALS@"
fi
if [ -f "$HOME/@HOSTS@" ]; then
  awk '@AWK@' "$HOME/@HOSTS@"
fi
if value="$(printenv "$bundles_name" 2>/dev/null)"; then """
    # The two literals are one text: the second starts in the middle of the line above.
    r"""printf 'bundles %s\n' "$value"; fi
if value="$(printenv "$tool_ref_name" 2>/dev/null)"; then """
    # The two literals are one text: the second starts in the middle of the line above.
    r"""printf 'tool %s\n' "$value"; fi
"""
)

COLLECT_SCRIPT = (
    _COLLECT_TEMPLATE.replace("@FILES@", " ".join(_MANAGED_FILES))
    .replace("@IDENTITY_GLOB@", _IDENTITY_GLOB)
    .replace("@IDENTITY_FOLDER@", _IDENTITY_FOLDER)
    .replace("@SETUP@", SETUP_CONTAINER_PATH)
    .replace("@STORE@", hostcreds.DEFAULT_STORE_DIR_NAME)
    .replace("@SUFFIX@", hostcreds.FRAGMENT_SUFFIX)
    .replace("@CREDENTIALS@", CREDENTIALS_PATH)
    .replace("@GITHUB_HOST@", GITHUB_HOST.replace(".", r"\."))
    .replace("@HOSTS@", GH_HOSTS_PATH)
    .replace("@AWK@", GH_HOSTS_AWK)
)

_READ_SCRIPT = TARGET_PRELUDE + '; cat "$target"'
_READ_IF_PRESENT_SCRIPT = (
    TARGET_PRELUDE + '; if [ -e "$target" ]; then cat "$target"; fi'
)

# What the collector prints a name for, and the places each name goes. The two lines
# that report the environment's record are apart from the names, since each may be empty
# and means something then: `bundles <comma list>` and `tool <ref text>`.
_GIT_ACCOUNT = "git-account"
_GH_ACCOUNT = "gh-account"
_ACCOUNT_KINDS = (_GIT_ACCOUNT, _GH_ACCOUNT)
_NAME_KINDS = ("file", "secret", "aws-export", *_ACCOUNT_KINDS)
_BUNDLES = "bundles"
_TOOL = "tool"

_ROUTE = re.compile(
    r"^\[includeIf "
    rf'"hasconfig:remote\.\*\.url:https://{re.escape(GITHUB_HOST)}/([^/"]+)/\*\*"\]\n'
    rf"\tpath = ~/{re.escape(_IDENTITY_FOLDER)}/identity-([^\n]+)$",
    re.MULTILINE,
)


class CollectError(RuntimeError):
    """The container's answer could not be read as a state, with what to do about it."""


class ContainerRunner(Protocol):
    """A command run inside the container: its argv, an optional stdin, and whether as
    root.

    A stdin of None is an empty one, so a command that reads stdin ends at once instead
    of waiting on the caller's own.
    """

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> CompletedProcess[str]: ...


class DockerExec:
    """`docker exec -i` of one container: the production `ContainerRunner`.

    `docker` is the command and the options before `exec`, such as `("docker",
    "--context", "engine")`, so a remote engine is reached by the same runner. `run` is
    a Mac-side runner (`hostcreds.subprocess_runner`). `docker exec` carries nothing of
    this machine's environment into the container, so a variable the command needs
    there is named in `environment` and goes as `-e NAME=value`.
    """

    def __init__(
        self,
        docker: Sequence[str],
        container: str,
        user: str,
        run: hostcreds.Runner,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self._docker = tuple(docker)
        self._container = container
        self._user = user
        self._run = run
        self._environment = dict(environment or {})

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> CompletedProcess[str]:
        user = ROOT_USER if root else self._user
        environment = [
            word
            for name, value in self._environment.items()
            for word in ("-e", f"{name}={value}")
        ]
        command = [
            *self._docker,
            "exec",
            "-i",
            *environment,
            "-u",
            user,
            self._container,
            *argv,
        ]
        return self._run(command, "" if stdin is None else stdin)


def read_file(
    container: ContainerRunner, path: str, *, missing_ok: bool = False
) -> str:
    """The text of one file of the container: a path from the home folder, or an
    absolute one.

    For files that hold no secret. A file that cannot be read is a `CollectError`; one
    that does not exist is too, unless `missing_ok` says it is the empty text.
    """
    script = _READ_IF_PRESENT_SCRIPT if missing_ok else _READ_SCRIPT
    done = container(["sh", "-c", script, "read", path])
    if done.returncode != 0:
        raise CollectError(
            f"reading {path} in the container failed: {first_line(done.stderr)}"
        )
    return done.stdout


def collect(
    profile: Profile,
    container: ContainerRunner,
    expected_settings: str,
    *,
    setup_text: str | None = None,
) -> State:
    """The `State` of `container`, found by one script and three comparisons.

    `expected_settings` is the text the push writes as the managed settings for
    `profile`; the provider is `profile.claude.provider` when the file is that text,
    `DIFFERS` when it is something else, and None when there is no file.
    `setup_text` is the text of the profile's setup script; the setup slot is the
    declared name when the delivered copy is that text, `DIFFERS` when a copy is there
    that is not, and None when none is there. A copy that is there with no text to
    compare reads as `DIFFERS`, which is the state of a copy a profile that names no
    script left behind.

    Raises:
        CollectError: the script fails, or its answer holds a line that is not a name.
    """
    done = container(
        [
            "sh",
            "-s",
            "--",
            CLAUDE_SETTINGS_PATH,
            hostcreds.AWS_EXPORT_FILE_PREFIX,
            BUNDLES_ENV,
            TOOL_REF_ENV,
        ],
        COLLECT_SCRIPT,
    )
    if done.returncode != 0:
        raise CollectError(
            f"collecting the state of the container failed (exit {done.returncode}): "
            f"{first_line(done.stderr)}"
        )
    answer = _parse(done.stdout)
    names = answer.names
    files = set(names["file"])
    if answer.settings_present:
        files.add(CLAUDE_SETTINGS_PATH)
    identity = (
        _identity(profile, read_file(container, IDENTITY_PATH))
        if IDENTITY_PATH in files
        else {}
    )
    return State(
        secrets=frozenset(names["secret"]),
        aws_export=frozenset(names["aws-export"]),
        gh_accounts=frozenset(names[_GH_ACCOUNT]),
        git_accounts=frozenset(names[_GIT_ACCOUNT]),
        identity=MappingProxyType(identity),
        provider=(
            _provider(profile, container, expected_settings)
            if answer.settings_present
            else None
        ),
        bundles=answer.bundles,
        tool=MappingProxyType({TOOL_ENTRY: answer.tool_ref} if answer.tool_ref else {}),
        files=frozenset(files),
        setup=(
            _setup_slot(profile, container, setup_text)
            if answer.setup_present
            else None
        ),
    )


def first_line(text: str) -> str:
    """The first line of `text` for a message, or a word that says there was none."""
    lines = text.strip().splitlines()
    return lines[0] if lines else "no message"


def _not_a_name() -> CollectError:
    return CollectError(
        "a line of the collector's answer is not a name it knows, which means a file "
        "name in the container holds a line break or a character that does not print; "
        "rename or remove that file and run it again"
    )


@dataclass(frozen=True)
class _Answer:
    """What `COLLECT_SCRIPT` printed: the names of each kind, whether the settings and
    the delivered setup script exist, the bundles the environment records (None when it
    records none, which is not an empty set) and the ref it records (empty for
    none)."""

    names: dict[str, list[str]]
    settings_present: bool
    setup_present: bool
    bundles: frozenset[str] | None
    tool_ref: str


def _parse(output: str) -> _Answer:
    """The answer of `COLLECT_SCRIPT`."""
    found: dict[str, list[str]] = {kind: [] for kind in _NAME_KINDS}
    settings_present = False
    setup_present = False
    bundles: frozenset[str] | None = None
    tool_ref = ""
    for line in output.splitlines():
        kind, separator, name = line.partition(" ")
        if line == "settings":
            settings_present = True
        elif line == "setup-file":
            setup_present = True
        elif kind == "gh-active" and separator:
            # which account is active is a check's to make, and a state has no place
            continue
        elif kind in _ACCOUNT_KINDS and separator:
            found[kind].append(_account_name(name))
        elif kind == _BUNDLES and name.isprintable():
            bundles = _bundle_names(name)
        elif kind == _TOOL and name.isprintable():
            tool_ref = name
        elif kind in _NAME_KINDS and name.strip() and name.isprintable():
            found[kind].append(name)
        else:
            raise _not_a_name()
    return _Answer(found, settings_present, setup_present, bundles, tool_ref)


def _bundle_names(record: str) -> frozenset[str]:
    """The bundles of a record, a comma list that is empty for none: each is a bundle of
    the vocabulary, or `UNRECOGNIZED`, since what a container's environment holds is not
    trusted to be a name."""
    if not record:
        return frozenset()
    return frozenset(
        name if name in BUNDLES else UNRECOGNIZED for name in record.split(",")
    )


def _account_name(name: str) -> str:
    """The name of an account, the user part of a credential line or a key of
    `hosts.yml`, when it is a GitHub user name, else `UNRECOGNIZED`."""
    return name if github_username_problem(name) is None else UNRECOGNIZED


def _provider(
    profile: Profile, container: ContainerRunner, expected_settings: str
) -> str:
    done = container(["cmp", "-s", "-", CLAUDE_SETTINGS_PATH], expected_settings)
    if done.returncode == 0:
        return profile.claude.provider
    if done.returncode == 1:
        return DIFFERS
    raise CollectError(
        "comparing the managed settings in the container failed (exit "
        f"{done.returncode}): "
        f"{first_line(done.stderr)}"
    )


def _setup_slot(
    profile: Profile, container: ContainerRunner, setup_text: str | None
) -> str:
    """What the state's setup slot holds for a delivered copy that is there: the name
    the profile declares when the copy is byte for byte its script, and `DIFFERS`
    when there is no script of the profile's to compare with, or the copy is not
    it."""
    if setup_text is None:
        return DIFFERS
    # The delivered path is home-relative, and `cmp` resolves a relative name from the
    # working folder, so the compare names it from `$HOME` the way the scripts of the
    # checks do with `TARGET_PRELUDE`.
    done = container(
        ["sh", "-c", f'cmp -s - "$HOME/{SETUP_CONTAINER_PATH}"', "compare"],
        setup_text,
    )
    if done.returncode == 0:
        return profile.setup if profile.setup is not None else DIFFERS
    if done.returncode == 1:
        return DIFFERS
    raise CollectError(
        "comparing the delivered setup script in the container failed (exit "
        f"{done.returncode}): "
        f"{first_line(done.stderr)}"
    )


def _identity(profile: Profile, text: str) -> dict[str, str]:
    """The account each scope commits as, read from the text of `profile-identity`."""
    identity = {DEFAULT_IDENTITY_SCOPE: DIFFERS}
    for account in profile.github.accounts:
        alone = replace(
            profile, github=replace(profile.github, default=account.username, orgs=())
        )
        if text.startswith(render_identity(alone)[IDENTITY_PATH]):
            identity[DEFAULT_IDENTITY_SCOPE] = account.username
            break
    for organization, account_name in _ROUTE.findall(text):
        identity[organization] = account_name
    return identity
