"""Push a profile into a container: declare what it holds, resolve every value, then
write it.

A push is four steps, and nothing in the container changes before the last.

1. Observe. `profile_state.collect` reads the container as a `State` of names.
2. Plan. `plan` is a pure function of the profile, the observed state, the managed
   settings text and the keychain project. It returns operations that say what to write
   and where each value comes from (a `Source`), what to remove because the profile no
   longer declares it, and which entries of the container's environment differ. It holds
   no secret, so it can be printed.
3. Prepare. Each operation resolves its source into a `Step`: the argv, the stdin that
   carries any value, and whether root runs it. Every value is asked of the Mac and
   every file the push rewrites is read in this step, so a credential the Mac cannot
   answer for, or a `~/.gitconfig` with a damaged stanza, stops the push before the
   first write.
4. Execute and check. The steps run in order and the first failure stops the push. Then
   the checks of `profile_checks` run over everything the push wrote, and a finding
   fails the push.

The last operation of a profile that names a setup script runs it, after every write
and every removal, as the container user, in the context the project script runs in
during postCreate. The project script of the same build is over before the push begins,
so the hook of a build always runs after it, and once: a push delivers the script, runs
it, and removes the copy of a profile that no longer names one.

A value travels on stdin only. The writer script takes the path, the mode, the mode of
the directory and an umask as arguments and the text on stdin, writes a temporary file
next to the target under that umask, sets the mode and renames it into place, so no
reader sees half a file and a zero umask in the exec widens nothing. A failure names the
item and quotes the first line of stderr, with the marker of a withheld text in place of
a line that has the shape of a credential, except for a step whose command is a tool
that may echo the value it is given (`Step.tool_may_echo_value`), whose stderr is not
quoted at all.

A `gh` account that the profile no longer declares is signed out of the container only:
the sign-out is `--no-revoke`, since the token in the container is a copy of the Mac's
own and a revocation would end the Mac's sign-in. It runs before any write, since it
also removes git's saved credentials for the host, which the push writes.

The bundles and the ref are never written: they are what the container's environment
records of how it was built, which a push cannot change. `PushReport.rebuild` names the
entries that differ, and the container has to be rebuilt to change them. One function,
`rebuild_entries`, picks those entries, and the diff, the push report and the
verification all use it, so none of the three can disagree with another about what needs
a rebuild.

The Claude settings are the provider's template in `.devcontainer/claude-providers/`
rendered through `gd_kit.profile.render_claude_settings`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from gd_kit.nesting import TooDeepError, parse_json
from gd_kit.profile.model import Profile, RenderError
from gd_kit.profile.redaction import REDACTED, credential_kind
from gd_kit.profile.render_agents import CLAUDE_SETTINGS_PATH, render_claude_settings
from gd_kit.profile.render_aws import AWS_CONFIG_PATH
from gd_kit.profile.render_git import (
    CREDENTIAL_CONFIG_PATH,
    CREDENTIALS_PATH,
    GITHUB_HOST,
    GitConfigError,
    ensure_identity_include,
    identity_paths,
)
from gd_kit.profile.state import (
    GH_HOSTS_PATH,
    REBUILD_SECTIONS,
    SECTION_GH_ACCOUNTS,
    Diff,
    Entry,
    State,
    desired_state,
    diff,
)

from devcontainer_config import gitcreds, hostcreds
from devcontainer_config.profile_checks import (
    GITCONFIG_PATH,
    ITEM_GH_HOSTS,
    ITEM_GIT_INCLUDE,
    ITEM_SETUP,
    PRIVATE_FILE,
    SHARED_FILE,
    FileSpec,
    aws_export_item,
    declared_checks,
    declared_files,
    fragment_path,
    gh_sign_in_item,
    git_usernames,
    item_of_path,
    rendered_texts,
    run_checks,
    secret_item,
)
from devcontainer_config.profile_state import (
    SETUP_CONTAINER_PATH,
    TARGET_PRELUDE,
    UNRECOGNIZED,
    CollectError,
    ContainerRunner,
    collect,
    first_line,
    read_file,
)

DEVCONTAINER_DIRECTORY = ".devcontainer"
PROVIDER_TEMPLATES_DIRECTORY = "claude-providers"

# Arguments: the path, the mode of the file, the mode of its directory or `-`, and the
# umask. The umask is the push's own, so the mode of the file does not depend on the
# exec that runs it.
#
# The one command that reads standard input is `cat`, which copies it to the file, and
# nothing prints it, so a line this script writes to stderr names a path, a mode or an
# error and never the value it was given. That is why `run_step` quotes the line for a
# write. A change that runs another command on the input, such as a validator or a
# filter, makes the write a step whose command is a tool that may echo the value, which
# `Step.tool_may_echo_value` says to withhold. The suite in
# `tests/test_profile_push_secret_stderr.py` runs this script for real and fails when a
# value reaches its stderr.
WRITE_SCRIPT = (
    "set -eu\n"
    + TARGET_PRELUDE
    + r"""
umask "$4"
directory="$(dirname "$target")"
mkdir -p "$directory"
if [ "$3" != "-" ]; then chmod "$3" "$directory"; fi
trap 'rm -f "$target.tmp"' EXIT
cat > "$target.tmp"
chmod "$2" "$target.tmp"
mv -f "$target.tmp" "$target"
"""
)
_REMOVE_SCRIPT = TARGET_PRELUDE + '; rm -f "$target"'
_CHMOD_SCRIPT = TARGET_PRELUDE + '; chmod "$2" "$target"'

# The umask that keeps a new file and the folders made for it as private as the file
# asks.
_PRIVATE_UMASK = "077"
_SHARED_UMASK = "022"
_GROUP_AND_OTHER = 0o077

_GH_LOGIN = ("gh", "auth", "login", "--with-token", "--insecure-storage", "--hostname")
# A sign-out is local to the container. Without `--no-revoke`, `gh` revokes the
# account's token on GitHub, and the container holds a copy of the token the Mac holds
# for that account, so the Mac's own sign-in would end with it. A `gh` that does not
# know the flag fails the step, and the push with it, quoting what `gh` said, which
# names the flag.
_GH_LOGOUT = ("gh", "auth", "logout", "--no-revoke", "--hostname")

# The context the delivered setup script runs in, the one `run_project_setup` builds for
# the project script during postCreate: the workspace folder named, its shell.env
# sourced, the workspace the working folder, and the container functions on BASH_ENV,
# so a script that wants `log_info` or the workspace has them. The script itself is the
# last command, so its own status is the step's.
#
# The workspace folder is the one argument, an absolute path the container knows, as the
# target of every write script is. What it runs is the delivered copy in the container
# user's home, and a run that fails fails the push, naming the item.
_RUN_SCRIPT = (
    'export WORK_DIR="$1"\n'
    'source "$1/shell.env"\n'
    'cd "${WORK_DIR}"\n'
    'BASH_ENV="$1/.devcontainer/devcontainer-functions.sh" '
    f'bash "$HOME/{SETUP_CONTAINER_PATH}"\n'
)
_RUN_ARGUMENTS = ("bash", "-c", _RUN_SCRIPT, "run-setup")


class PushError(RuntimeError):
    """A push that cannot finish, with the item it stopped at and what to do about
    it."""


def provider_templates_dir(root: Path) -> Path:
    """The folder of the Claude provider templates in the checkout at `root`."""
    return root / DEVCONTAINER_DIRECTORY / PROVIDER_TEMPLATES_DIRECTORY


def load_provider_template(templates_dir: Path, provider: str) -> dict[str, object]:
    """The template of `provider`: `<templates_dir>/<provider>.json`, a JSON object.

    Raises:
        PushError: the file cannot be read, is not JSON, is nested too deeply, or is not
            a JSON object.
    """
    path = templates_dir / f"{provider}.json"
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise PushError(
            f"the Claude provider template {path} cannot be read: "
            f"{error.strerror or error}. "
            f"Restore it from the repository, then run it again"
        ) from error
    try:
        loaded = parse_json(text, f"the Claude provider template {path}")
    except json.JSONDecodeError as error:
        raise PushError(
            f"the Claude provider template {path} is not valid JSON: {error}"
        ) from error
    except TooDeepError as error:
        raise PushError(str(error)) from error
    if not isinstance(loaded, dict):
        raise PushError(f"the Claude provider template {path} must be a JSON object")
    return loaded


def managed_settings_text(profile: Profile, template: dict[str, object]) -> str:
    """The text of the managed settings file for `profile` from the template of its
    provider.

    Raises:
        PushError: the profile cannot be rendered into this template.
    """
    try:
        settings = render_claude_settings(profile, template)
    except RenderError as error:
        raise PushError(
            f"the managed settings for the provider {profile.claude.provider} cannot "
            "be "
            f"rendered: {error}"
        ) from error
    return json.dumps(settings, indent=2) + "\n"


def settings_for(profile: Profile, templates_dir: Path) -> str:
    """The managed settings text of `profile`, from the template of its own provider."""
    template = load_provider_template(templates_dir, profile.claude.provider)
    return managed_settings_text(profile, template)


def setup_for(profile: Profile, profile_dir: Path | None) -> str | None:
    """The text of the profile's setup script, read from the profile folder, or None
    when the profile names none.

    The file is read here, before the container is observed, so a folder that does not
    hold it stops the push before anything changes. A script is not a secret, but it is
    read and carried like one until it is written, which is why it never sits on a
    command line.

    Raises:
        PushError: the profile names a script and no folder was given to read it from,
            or the file cannot be read, or is not UTF-8 text, which no push could
            deliver.
    """
    if profile.setup is None:
        return None
    if profile_dir is None:
        raise PushError(
            f"the profile names the setup script {profile.setup}: give the push the "
            "profile folder to read it from"
        )
    path = profile_dir / profile.setup
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise PushError(
            f"the setup script the profile names cannot be read: {path}: "
            f"{error.strerror or error}"
        ) from error
    except UnicodeDecodeError as error:
        raise PushError(
            f"the setup script the profile names is not UTF-8 text, which cannot be "
            f"delivered: {path}: {error.reason}"
        ) from error


@dataclass(frozen=True)
class Context:
    """The two machines a step is prepared against: the Mac that holds values, and the
    container."""

    mac: hostcreds.Runner
    container: ContainerRunner


class Source(Protocol):
    """Where the text of a write comes from. A source holds a name, never a value."""

    def resolve(self, context: Context) -> str:
        """The text, asked of the Mac or read from the container, at the time of the
        push."""
        ...


@dataclass(frozen=True)
class Literal:
    """Text the plan already holds, which has no secret in it."""

    text: str

    def resolve(self, context: Context) -> str:
        return self.text


@dataclass(frozen=True)
class Fragment:
    """The fragment of one credential: its value asked of the keychain or of `aws`.

    `profile` is the profile being pushed, which the fragment's expiry notice names in
    the `make push-creds PROFILE=<profile>` command it prints, and which a keychain item
    that cannot be read names in the `make creds-init PROFILE=<profile>` command that
    stores it.
    """

    spec: hostcreds.CredentialSpec
    profile: str

    def resolve(self, context: Context) -> str:
        try:
            credential = hostcreds.resolve(self.spec, context.mac)
        except hostcreds.ResolutionError as error:
            if self.spec.source != hostcreds.SOURCE_KEYCHAIN:
                raise
            store = hostcreds.make_command("creds-init", self.profile)
            raise hostcreds.ResolutionError(
                f"{error}\nIf the item is missing or holds no password (an empty one "
                "under another "
                f"account is named, with what removes it), store it with: {store}"
            ) from error
        return hostcreds.render_env_fragment(credential, self.profile)


@dataclass(frozen=True)
class GitStore:
    """The `~/.git-credentials` text: each named account asked of the Mac's credential
    helper."""

    host: str
    usernames: tuple[str, ...]

    def resolve(self, context: Context) -> str:
        accounts = gitcreds.resolve_profile_accounts(
            self.host, self.usernames, context.mac
        )
        return gitcreds.render_credentials(self.host, accounts)


@dataclass(frozen=True)
class GhToken:
    """The token `gh` holds on the Mac for one account, as `gh auth login` reads it on
    stdin."""

    host: str
    username: str

    def resolve(self, context: Context) -> str:
        return gitcreds.resolve_gh_token(self.host, self.username, context.mac) + "\n"


@dataclass(frozen=True)
class GitconfigWithInclude:
    """`~/.gitconfig` as the container holds it, with the identity include made the last
    thing."""

    def resolve(self, context: Context) -> str:
        return ensure_identity_include(
            read_file(context.container, GITCONFIG_PATH, missing_ok=True)
        )


@dataclass(frozen=True)
class Step:
    """One command in the container, ready to run: nothing in it is left to resolve.

    `tool_may_echo_value` is true when the command is a tool that is given a value on
    standard input and reports on what it was given. What such a tool says when it
    fails may repeat the value, and nothing here can tell, so `run_step` quotes none of
    it. Only the `gh` sign-in is such a step. Every other step runs the push's own
    script, which prints none of its input (`WRITE_SCRIPT`), or a command that is given
    no value, so `run_step` quotes the first line of what it said.

    The flag defaults to quoting. A new kind of step must be added to the sweep in
    `tests/test_profile_push_secret_stderr.py`, which fails until it is, and a step
    whose command is a tool that may echo a value must set the flag.
    """

    item: str
    argv: tuple[str, ...]
    stdin: str | None = field(default=None, repr=False)
    root: bool = False
    tool_may_echo_value: bool = False


class Operation(Protocol):
    """One thing a push does, named by its item."""

    @property
    def item(self) -> str: ...

    @property
    def removes(self) -> bool:
        """True when the operation takes something away, so a report says `removed`."""
        ...

    def prepare(self, context: Context) -> Step:
        """Resolve what the operation needs into one step. Nothing is changed."""
        ...


def _umask(mode: int) -> str:
    return _SHARED_UMASK if mode & _GROUP_AND_OTHER else _PRIVATE_UMASK


@dataclass(frozen=True)
class WriteFile:
    """Write `source` to a file, at its mode and in a directory of its mode."""

    file: FileSpec
    source: Source

    @property
    def item(self) -> str:
        return self.file.item

    @property
    def removes(self) -> bool:
        return False

    def prepare(self, context: Context) -> Step:
        file = self.file
        text = self.source.resolve(context)
        argv = (
            "sh",
            "-c",
            WRITE_SCRIPT,
            "write",
            file.path,
            f"{file.mode:o}",
            "-" if file.dir_mode is None else f"{file.dir_mode:o}",
            _umask(file.mode),
        )
        return Step(file.item, argv, text, file.root)


@dataclass(frozen=True)
class RemoveFile:
    """Remove a file the profile no longer declares. A file that is already gone is
    fine."""

    item: str
    path: str

    @property
    def removes(self) -> bool:
        return True

    def prepare(self, context: Context) -> Step:
        return Step(self.item, ("sh", "-c", _REMOVE_SCRIPT, "remove", self.path))


@dataclass(frozen=True)
class SetMode:
    """Set the mode of a file another program wrote."""

    item: str
    path: str
    mode: int

    @property
    def removes(self) -> bool:
        return False

    def prepare(self, context: Context) -> Step:
        return Step(
            self.item, ("sh", "-c", _CHMOD_SCRIPT, "chmod", self.path, f"{self.mode:o}")
        )


@dataclass(frozen=True)
class GhLogin:
    """Sign `gh` in as one account with its token on stdin."""

    host: str
    username: str

    @property
    def item(self) -> str:
        return gh_sign_in_item(self.username)

    @property
    def removes(self) -> bool:
        return False

    def prepare(self, context: Context) -> Step:
        token = GhToken(self.host, self.username)
        return Step(
            self.item,
            (*_GH_LOGIN, self.host),
            token.resolve(context),
            tool_may_echo_value=True,
        )


@dataclass(frozen=True)
class GhLogout:
    """Sign `gh` out of an account the profile no longer declares."""

    host: str
    username: str

    @property
    def item(self) -> str:
        return f"gh sign-out {self.username}"

    @property
    def removes(self) -> bool:
        return True

    def prepare(self, context: Context) -> Step:
        return Step(self.item, (*_GH_LOGOUT, self.host, "--user", self.username))


@dataclass(frozen=True)
class RunScript:
    """Run the delivered setup script in the container, as the container user.

    The script runs once a push has written everything, in the context the project
    script runs in during postCreate, which by then has finished: the hook of a build
    therefore runs after the project script did, and after every write of the push.
    Nothing travels on its standard input, and what it prints goes to the push's own,
    which `run_step` quotes the first line of when it fails.
    """

    workspace: str

    @property
    def item(self) -> str:
        return ITEM_SETUP

    @property
    def removes(self) -> bool:
        return False

    def prepare(self, context: Context) -> Step:
        return Step(self.item, (*_RUN_ARGUMENTS, self.workspace))


# The entry of a `gh` account that is named by something that is no GitHub user name,
# which a pasted token can be. The state holds `UNRECOGNIZED` in the place of every such
# name, so this is the one entry for all of them, and no sign-out can be given its name.
# A push refuses it, and the verification sends the person to the same two remedies: the
# first of them is this sentence, and the other is a rebuild, which is a new container.
NAMELESS_GH_ACCOUNT = Entry(SECTION_GH_ACCOUNTS, UNRECOGNIZED)
REMOVE_BY_HAND = f"remove that entry from ~/{GH_HOSTS_PATH} in the container by hand"


@dataclass(frozen=True)
class Plan:
    """What a push does: the operations in order, and the entries that need a
    rebuild."""

    operations: tuple[Operation, ...]
    rebuild: tuple[Entry, ...]

    @property
    def removed_items(self) -> tuple[str, ...]:
        return tuple(
            operation.item for operation in self.operations if operation.removes
        )

    @property
    def written_items(self) -> tuple[str, ...]:
        return tuple(
            operation.item for operation in self.operations if not operation.removes
        )

    @property
    def ran_items(self) -> tuple[str, ...]:
        """The items the plan runs, in order: the setup script of a profile that names
        one, and nothing for a profile that names none."""
        return tuple(
            operation.item
            for operation in self.operations
            if isinstance(operation, RunScript)
        )


def plan(
    profile: Profile,
    observed: State,
    settings_text: str,
    keychain_project: str,
    *,
    setup_text: str | None = None,
    workspace: str | None = None,
) -> Plan:
    """The operations that make a container that holds `observed` match `profile`.

    A file the profile owns is always written, and what `observed` holds that the
    profile does not declare is removed: a secret or an AWS session fragment, a managed
    file, a delivered setup script, and a `gh` sign-in. Nothing is read or run here, so
    the plan names where each value comes from and holds none. `setup_text` is the text
    of the profile's setup script, which the caller read from the profile folder, and
    `workspace` is the folder of the checkout in the container, which the run of the
    script runs from; a profile that names a script with either missing is refused,
    since the plan would have nowhere to take the copy from and nowhere to run it.

    The sign-outs come first. Besides the account, a sign-out removes git's saved
    credentials for the host, which is the `~/.git-credentials` this plan writes, so
    nothing may be written ahead of the last one that it would take away.

    The run of the setup script is the last operation, after every write and every
    removal: the declarative state is in place before the hook acts, and the project
    script of the same build ran during postCreate, which is over before the push
    began.

    An account of `hosts.yml` that `observed` names `UNRECOGNIZED` is one that no
    sign-out can name, since `gh auth logout` takes a user name and the entry has none.
    The plan refuses it, whether or not the profile has the push run `gh`, so the
    person is told at the push to remove the entry or rebuild, and no command is given
    a name that is not one.

    Raises:
        PushError: a name in the profile cannot be written, the profile cannot be
            rendered, a named setup script has no text or no workspace to run in, or an
            account of `gh` in the container has no name that a command could be given.
    """
    try:
        specs = hostcreds.specs_from_profile(profile, keychain_project)
        files = {file.path: file for file in declared_files(profile)}
        texts = rendered_texts(profile, settings_text, setup_text=setup_text)
        fragments = [
            (spec, fragment_path(hostcreds.fragment_filename(spec))) for spec in specs
        ]
    except (hostcreds.HostCredsError, RenderError) as error:
        raise PushError(str(error)) from error
    if NAMELESS_GH_ACCOUNT.name in observed.gh_accounts:
        raise PushError(
            "an account of the container's gh hosts.yml is named by something that is "
            "not a GitHub user name, such as a token, so no gh command can name it, "
            f"and nothing was changed: {REMOVE_BY_HAND}, or run "
            f"`{hostcreds.make_command('rebuild', profile.name)}`, which recreates "
            "the container, keeps the volumes that outlive a rebuild and pushes the "
            "profile again"
        )
    desired = desired_state(profile)
    operations: list[Operation] = []
    if profile.github.gh:
        operations += _gh_sign_outs(profile, observed)
    operations += [
        WriteFile(files[path], Fragment(spec, profile.name)) for spec, path in fragments
    ]
    operations.append(
        WriteFile(
            files[CREDENTIALS_PATH], GitStore(GITHUB_HOST, git_usernames(profile))
        )
    )
    operations += [
        WriteFile(files[path], Literal(texts[path]))
        for path in (CREDENTIAL_CONFIG_PATH, *identity_paths(profile))
    ]
    operations.append(
        WriteFile(
            FileSpec(ITEM_GIT_INCLUDE, GITCONFIG_PATH, SHARED_FILE),
            GitconfigWithInclude(),
        )
    )
    if profile.github.gh:
        operations += _gh_sign_ins(profile)
    if profile.aws.profiles:
        operations.append(
            WriteFile(files[AWS_CONFIG_PATH], Literal(texts[AWS_CONFIG_PATH]))
        )
    operations.append(WriteFile(files[CLAUDE_SETTINGS_PATH], Literal(settings_text)))
    run_workspace: str | None = None
    if profile.setup is not None:
        if setup_text is None or workspace is None:
            raise PushError(
                f"the profile names the setup script {profile.setup}: give the push "
                "the profile folder to read it from and the workspace folder of the "
                "container to run it in"
            )
        operations.append(WriteFile(files[SETUP_CONTAINER_PATH], Literal(setup_text)))
        run_workspace = workspace
    operations += _removals(desired, observed)
    if run_workspace is not None:
        operations.append(RunScript(workspace=run_workspace))
    return Plan(tuple(operations), rebuild_entries(diff(desired, observed)))


def _gh_sign_outs(profile: Profile, observed: State) -> list[Operation]:
    """Sign `gh` out of each account the container holds and the profile no longer
    declares."""
    declared = {account.username for account in profile.github.accounts}
    return [
        GhLogout(GITHUB_HOST, username)
        for username in sorted(observed.gh_accounts - declared)
    ]


def _gh_sign_ins(profile: Profile) -> list[Operation]:
    """Sign in every declared account with the default last so it is active, then set
    the mode."""
    default = profile.github.default
    others = sorted(
        a.username for a in profile.github.accounts if a.username != default
    )
    operations: list[Operation] = [
        GhLogin(GITHUB_HOST, username) for username in (*others, default)
    ]
    operations.append(SetMode(ITEM_GH_HOSTS, GH_HOSTS_PATH, PRIVATE_FILE))
    return operations


def _removals(desired: State, observed: State) -> list[Operation]:
    """The files and fragments the container holds and the profile does not declare.

    A name here comes from a file name in the container, so its path is the file name
    again and is not checked against the rules for a name in a profile. The delivered
    setup script is its own slot and not in the files, so its removal names the item
    and the path the one constant of it names.
    """
    removals: list[Operation] = [
        RemoveFile(item_of_path(path), path)
        for path in sorted(observed.files - desired.files)
    ]
    if observed.setup is not None and desired.setup is None:
        removals.append(RemoveFile(ITEM_SETUP, SETUP_CONTAINER_PATH))
    removals += [
        RemoveFile(
            secret_item(name), fragment_path(f"{name}{hostcreds.FRAGMENT_SUFFIX}")
        )
        for name in sorted(observed.secrets - desired.secrets)
    ]
    removals += [
        RemoveFile(
            aws_export_item(name),
            fragment_path(
                f"{hostcreds.AWS_EXPORT_FILE_PREFIX}{name}{hostcreds.FRAGMENT_SUFFIX}"
            ),
        )
        for name in sorted(observed.aws_export - desired.aws_export)
    ]
    return removals


def rebuild_entries(difference: Diff) -> tuple[Entry, ...]:
    """The entries of `difference` that only a rebuild applies, sorted by section and
    name.

    They are the entries of the sections the container's environment records
    (`REBUILD_SECTIONS`: the bundles and the ref), whether the profile adds them,
    changes them or no longer has them. A push cannot do any of the three, so each is
    reported and none is written. This is the one place that choice is made: the diff,
    the push report and the verification all read it from here.
    """
    return tuple(
        sorted(
            (
                entry
                for entry in (
                    *difference.added,
                    *difference.changed,
                    *difference.removed,
                )
                if entry.section in REBUILD_SECTIONS
            ),
            key=lambda entry: (entry.section, entry.name),
        )
    )


# What a report says of an entry that needs a rebuild, as the problem after its item:
# what is wrong, and that only a rebuild changes it. The one entry that says a record is
# missing is worded for that, since a rebuild records what a container was built with
# and changes nothing.
REBUILD_DIFFERS = (
    "differs from the container's environment, which only a rebuild changes"
)
REBUILD_UNRECORDED = (
    "the container was built before bundles were recorded, and only a rebuild records "
    "them"
)


def rebuild_problem(entry: Entry) -> str:
    """What is wrong with an entry that needs a rebuild, as the push report and the
    verification say it after the entry's item."""
    return REBUILD_UNRECORDED if entry.unrecorded else REBUILD_DIFFERS


# The last line of a push, which says which of two things is true. The first is the line
# the documents quote as what a build ends with.
CLOSING_COMPLETE = "the profile is in the container"
CLOSING_WAITING = (
    "the profile's files and credentials are in the container, and the entries listed "
    "above wait "
    "for a rebuild: {rebuild}"
)


def compare(
    profile: Profile,
    settings_text: str,
    container: ContainerRunner,
    *,
    setup_text: str | None = None,
) -> Diff:
    """What a push of `profile` would add to, change in and remove from `container`.

    `setup_text` is the text of the profile's setup script, which the delivered copy is
    compared with, as `collect` says.

    Raises:
        CollectError: the container cannot be read as a state.
    """
    return diff(
        desired_state(profile),
        collect(profile, container, settings_text, setup_text=setup_text),
    )


def diff_lines(profile_name: str, difference: Diff) -> tuple[str, ...]:
    """What `difference` says, one line for each entry: a mark, the section and the
    name.

    `+` is what a push would add, `~` what it would change and `-` what it would remove.
    An entry that only a rebuild applies says which command does, since a push cannot,
    and the entry that says a container records no bundles adds that the rebuild records
    them. No line holds a value. A difference with no entry is one line that says the
    container matches.
    """
    if difference.is_empty:
        return (f"the container matches the profile {profile_name}",)
    rebuild = set(rebuild_entries(difference))

    def line(mark: str, entry: Entry) -> str:
        text = f"{mark} {entry.label}"
        if entry in rebuild:
            records = ", which records it" if entry.unrecorded else ""
            text += f" (needs a rebuild: make rebuild PROFILE={profile_name}{records})"
        return text

    return (
        *(line("+", entry) for entry in difference.added),
        *(line("~", entry) for entry in difference.changed),
        *(line("-", entry) for entry in difference.removed),
    )


def diff_profile(
    profile: Profile,
    *,
    templates_dir: Path,
    container: ContainerRunner,
    profile_dir: Path | None = None,
) -> Diff:
    """`compare`, with the managed settings text taken from the profile's provider
    template and the setup script from the profile folder.

    Raises:
        PushError: the provider template cannot be used.
        CollectError: the container cannot be read as a state.
    """
    return compare(
        profile,
        settings_for(profile, templates_dir),
        container,
        setup_text=setup_for(profile, profile_dir),
    )


def prepare(planned: Plan, context: Context) -> tuple[Step, ...]:
    """Every step of `planned`, resolved, before any of them runs.

    Raises:
        PushError: a value cannot be had, naming the item it was for.
    """
    steps: list[Step] = []
    for operation in planned.operations:
        try:
            steps.append(operation.prepare(context))
        except (
            hostcreds.HostCredsError,
            gitcreds.GitCredsError,
            GitConfigError,
            CollectError,
        ) as error:
            raise PushError(
                f"{operation.item}: {str(error).removeprefix('ERROR: ')}"
            ) from error
    return tuple(steps)


def _said(stderr: str) -> str:
    """The first line of `stderr` for a message, or the marker of a withheld text when
    the line has the shape of a credential.

    This is a second layer. The shape check knows the credentials the repository's own
    scanner knows, so it cannot see an opaque value, and the first layer is that the
    steps that are quoted run no command that prints a value.
    """
    line = first_line(stderr)
    return REDACTED if credential_kind(line) is not None else line


def run_step(step: Step, container: ContainerRunner) -> None:
    """Run one step, or raise `PushError` naming its item.

    The first line of stderr is quoted, as `_said` has it, unless the step's command is
    a tool that may echo the value it is given and nothing here can tell.
    """
    done = container(step.argv, step.stdin, root=step.root)
    if done.returncode == 0:
        return
    detail = "" if step.tool_may_echo_value else f": {_said(done.stderr)}"
    raise PushError(f"{step.item} failed (exit {done.returncode}){detail}")


@dataclass(frozen=True)
class PushReport:
    """What a push did, by item, and the entries that wait for a rebuild. It holds no
    value."""

    written: tuple[str, ...]
    removed: tuple[str, ...]
    ran: tuple[str, ...]
    rebuild: tuple[Entry, ...]

    def lines(self) -> tuple[str, ...]:
        return (
            *(f"wrote {item}" for item in self.written),
            *(f"removed {item}" for item in self.removed),
            *(f"ran {item}" for item in self.ran),
            *(f"{entry.label}: {rebuild_problem(entry)}" for entry in self.rebuild),
        )

    def closing(self, profile_name: str) -> str:
        """The last line of a push: what is in the container, and what still waits for a
        rebuild.

        A push that leaves entries for a rebuild cannot say the profile is in the
        container, since the lines above it say some of it is not, so it says what is in
        and what waits.
        """
        if not self.rebuild:
            return CLOSING_COMPLETE
        return CLOSING_WAITING.format(
            rebuild=hostcreds.make_command("rebuild", profile_name)
        )


def push(
    profile: Profile,
    *,
    templates_dir: Path,
    keychain_project: str,
    container: ContainerRunner,
    mac: hostcreds.Runner,
    profile_dir: Path | None = None,
    workspace: str | None = None,
) -> PushReport:
    """Make `container` hold what `profile` declares, then check that it does.

    `profile_dir` is the folder of the profile, which the setup script is read from,
    and `workspace` is the folder of the checkout in the container, which the run of
    that script runs from; a profile that names a script refuses a push that gives
    neither.

    Raises:
        PushError: a template or a value cannot be had, a step fails, or the container
            does not match the profile after the steps. Nothing is written until every
            value is in hand.
    """
    settings_text = settings_for(profile, templates_dir)
    setup_text = setup_for(profile, profile_dir)
    try:
        observed = collect(profile, container, settings_text, setup_text=setup_text)
    except CollectError as error:
        raise PushError(
            f"reading the state of the container failed: {error}"
        ) from error
    planned = plan(
        profile,
        observed,
        settings_text,
        keychain_project,
        setup_text=setup_text,
        workspace=workspace,
    )
    steps = prepare(planned, Context(mac, container))
    for step in steps:
        run_step(step, container)
    _require_matching(profile, settings_text, setup_text, container)
    return PushReport(
        planned.written_items, planned.removed_items, planned.ran_items, planned.rebuild
    )


def _require_matching(
    profile: Profile,
    settings_text: str,
    setup_text: str | None,
    container: ContainerRunner,
) -> None:
    _, findings = run_checks(
        declared_checks(profile, settings_text, setup_text=setup_text), container
    )
    if findings:
        problems = "; ".join(
            f"{finding.item} {finding.problem}" for finding in findings
        )
        raise PushError(
            f"the container does not match the profile after the push: {problems}"
        )
