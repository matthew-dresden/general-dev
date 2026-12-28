"""What a profile owns in a container, and the checks that prove it is there.

`declared_files` is the one list of the files a profile owns, each with the item name a
report uses, its path, its mode and, where the push creates one, the mode of its
directory. `rendered_texts` is the text of each file that holds no secret. The push
writes from these lists and the checks below read the same lists, so the two cannot
disagree about a mode.

A check is one question put to the container, answered with None when it holds or with a
sentence that says what is wrong. A sentence names a mode, a state or a missing thing
and never a value, so a report built from findings can be printed. `declared_checks` is
every check a profile asks for: each file by its mode and, when it has rendered text, by
that text; the git store answering for each account with no VS Code attached; `gh`
signed in as each account with the default active; and the identity include being the
last thing in `~/.gitconfig`.

`bundle_checks` is the probe of what the container holds, apart from what it records:
one check for each bundle, which looks for the bundle's commands in the container user's
login shell and expects them present when the profile selects the bundle and absent when
it does not. It is not part of `declared_checks`, which a push runs over what it wrote:
a push cannot install a tool, so a container that lacks one is pushed to like any other,
and the verification is what says so. The checks of what a shell and a clock make of the
files a push wrote are `profile_provider`'s, and the lookup of the login shell and the
sentences for a check that could not look are here, for each of them to share.

Nothing here writes to the container.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol

from gd_kit.profile.bundles import BUNDLE_COMMANDS, BUNDLES
from gd_kit.profile.model import Profile
from gd_kit.profile.render_agents import CLAUDE_SETTINGS_PATH
from gd_kit.profile.render_aws import AWS_CONFIG_PATH, render_aws_config
from gd_kit.profile.render_git import (
    CREDENTIAL_CONFIG_PATH,
    CREDENTIALS_PATH,
    GITHUB_HOST,
    IDENTITY_BEGIN_MARKER,
    IDENTITY_PATH,
    GitConfigError,
    ensure_identity_include,
    identity_paths,
    render_credential_config,
    render_identity,
    routed_accounts,
)
from gd_kit.profile.state import GH_HOSTS_PATH

from devcontainer_config import hostcreds
from devcontainer_config.profile_state import (
    GH_HOSTS_AWK,
    IDENTITY_FILE_PREFIX,
    SETUP_CONTAINER_PATH,
    TARGET_PRELUDE,
    CollectError,
    ContainerRunner,
    read_file,
)

GITCONFIG_PATH = ".gitconfig"

PRIVATE_FILE = 0o600
PRIVATE_DIRECTORY = 0o700
SHARED_FILE = 0o644
SHARED_DIRECTORY = 0o755
# The delivered setup script: runnable by the container user, in a folder as open as
# the file, since a script holds no credential.
RUNNABLE_FILE = 0o755
RUNNABLE_DIRECTORY = 0o755

ITEM_GIT_CREDENTIALS = "git credentials file"
ITEM_GIT_CONFIG = "git credential config"
ITEM_GIT_INCLUDE = "git include stanza"
ITEM_GIT_IDENTITY = "git identity profile-identity"
ITEM_GH_HOSTS = "gh hosts file"
ITEM_GH_ACTIVE = "gh active account"
ITEM_AWS_CONFIG = "aws config"
ITEM_SETTINGS = "claude managed settings"
ITEM_SETUP = "profile setup script"

# What `FileCheck`'s script exits with, and what each exit says is wrong with the file.
# They are the script's own numbers, so no other failure can read as one of them.
_FILE_PROBLEMS: Mapping[int, str] = {
    11: "is missing",
    12: "is empty",
    13: "has the wrong mode",
    14: "is in a directory with the wrong mode",
    15: "differs from what the profile renders",
}

# `find -maxdepth 0 -perm` and `cmp -s` are in every `find` and `cmp`, so the same
# script runs against the container whichever libc it has.
_CHECK_FILE_SCRIPT = (
    TARGET_PRELUDE
    + r"""
[ -f "$target" ] || exit 11
[ -s "$target" ] || exit 12
[ -n "$(find "$target" -maxdepth 0 -perm "$2")" ] || exit 13
if [ "$3" != "-" ]; then
  [ -n "$(find "$(dirname "$target")" -maxdepth 0 -perm "$3")" ] || exit 14
fi
if [ "$4" = "text" ]; then cmp -s - "$target" || exit 15; fi
"""
)
# What the scripts of the checks that start the container user's login shell exit with
# when there is none to start: its own number, so no other failure can read as it. A
# user that `id` cannot name, a passwd entry that `getent` cannot give, and an entry
# whose shell field is empty are the same case, so they are one number and one sentence.
NO_LOGIN_SHELL_STATUS = 21

# The container user's login shell is the shell of the user's passwd entry. The lookup
# is the first lines of every script that starts it, so the bundle probe and the check
# of a provider's key find the shell the same way.
LOGIN_SHELL_LOOKUP = (
    r"""user="$(id -un)"
[ -n "$user" ] || exit @NO_LOGIN_SHELL@
shell="$(getent passwd "$user" | cut -d: -f7)"
[ -n "$shell" ] || exit @NO_LOGIN_SHELL@
"""
).replace("@NO_LOGIN_SHELL@", str(NO_LOGIN_SHELL_STATUS))

# What a check says when it could not look, which no check reads as a pass. They are
# spelled once here, for every check that runs a program in the container.
NO_LOGIN_SHELL = "could not be checked: the container user has no login shell"
NOT_UNDERSTOOD = "could not be checked: the container's answer was not understood"


def exited(status: int, why: str | None = None) -> str:
    """What a check says when its program ended with `status`: the status, and `why`
    when the status is one the program gives a meaning. Nothing the container printed
    is part of it."""
    said = f"could not be checked (the check exited {status})"
    return said if why is None else f"{said}: {why}"


# A login shell is what the node feature's PATH is set up for, so the global npm tools
# are on it and are not on the PATH of a plain exec, which is why the probe does not
# run `command -v` in the exec's own shell. The arguments are the commands. Each one
# found is printed as `found <command>`, and only such a line is read, so a message of
# the day or a notice that a profile script prints is never taken for a command.
# `command -v` is in every POSIX shell, so the same script works under bash and zsh.
_BUNDLE_PROBE_SCRIPT = (
    LOGIN_SHELL_LOOKUP
    + r"""exec "$shell" -lc 'for name in "$@"; do
  if command -v "$name" >/dev/null 2>&1; then printf "found %s\n" "$name"; fi
done' probe "$@"
"""
)
_FOUND = "found "
_GH_SCRIPT = f'awk "$2" "$HOME/{GH_HOSTS_PATH}" | grep -Fqx -- "$1"'
# One `git credential fill` inside the container, with the extension's socket variable
# removed and prompting off, which is how a process with no VS Code attached sees git.
# Only its exit status leaves the container: the answer, which holds the password, stops
# at `grep`.
_GIT_STORE_SCRIPT = (
    "env -u REMOTE_CONTAINERS_IPC GIT_TERMINAL_PROMPT=0 git credential fill | grep -q "
    '"^password=."'
)


@dataclass(frozen=True)
class Finding:
    """One thing that is wrong: the item and a sentence that names it, never a value.

    `rebuild` is True for an item that a push cannot fix and only a rebuild does: the
    person is told which command to run from it. `by_hand` is True for an item that a
    push refuses to touch and only the person's own edit or a rebuild clears, which
    the person is told as such.
    """

    item: str
    problem: str
    rebuild: bool = False
    by_hand: bool = False


class Check(Protocol):
    """One question put to the container."""

    @property
    def item(self) -> str: ...

    def run(self, container: ContainerRunner) -> str | None:
        """None when it holds, otherwise what is wrong."""
        ...


@dataclass(frozen=True)
class FileSpec:
    """A file a profile owns in the container: where, how private, and whether root
    writes it."""

    item: str
    path: str
    mode: int
    dir_mode: int | None = None
    root: bool = False


def secret_item(name: str) -> str:
    """The item name of the fragment of the secret `name`."""
    return f"secret {name}"


def aws_export_item(profile: str) -> str:
    """The item name of the fragment of the exported session of an AWS profile."""
    return f"aws export {profile}"


def git_store_item(username: str) -> str:
    """The item name of the git credential of one account."""
    return f"git credentials of {username}"


def gh_sign_in_item(username: str) -> str:
    """The item name of the `gh` sign-in of one account."""
    return f"gh sign-in {username}"


def fragment_path(filename: str) -> str:
    """The home-relative path of a fragment in the store directory."""
    return f"{hostcreds.DEFAULT_STORE_DIR_NAME}/{filename}"


def git_usernames(profile: Profile) -> tuple[str, ...]:
    """The accounts that get a credential: the default, then each account a route
    names."""
    default = profile.github.default
    return (default, *(name for name in routed_accounts(profile) if name != default))


def item_of_path(path: str) -> str:
    """The item name of a managed file, for one the container holds and the profile
    dropped.

    Raises:
        ValueError: the path is not one a profile manages.
    """
    fixed = {
        CREDENTIALS_PATH: ITEM_GIT_CREDENTIALS,
        CREDENTIAL_CONFIG_PATH: ITEM_GIT_CONFIG,
        IDENTITY_PATH: ITEM_GIT_IDENTITY,
        GH_HOSTS_PATH: ITEM_GH_HOSTS,
        AWS_CONFIG_PATH: ITEM_AWS_CONFIG,
        CLAUDE_SETTINGS_PATH: ITEM_SETTINGS,
    }
    if path in fixed:
        return fixed[path]
    if path.startswith(IDENTITY_FILE_PREFIX):
        return f"git identity of {path.removeprefix(IDENTITY_FILE_PREFIX)}"
    raise ValueError(f"{path} is not a file a profile manages, so it has no item name")


def declared_files(profile: Profile) -> tuple[FileSpec, ...]:
    """Every file the profile owns in the container, in the order a push writes them.

    Raises:
        hostcreds.HostCredsError: a secret or an AWS profile name is not safe in a path.
    """
    files = [
        *(
            FileSpec(
                secret_item(secret.name),
                fragment_path(hostcreds.secret_fragment_filename(secret.name)),
                PRIVATE_FILE,
                PRIVATE_DIRECTORY,
            )
            for secret in profile.secrets
        ),
        *(
            FileSpec(
                aws_export_item(exported),
                fragment_path(hostcreds.aws_export_fragment_filename(exported)),
                PRIVATE_FILE,
                PRIVATE_DIRECTORY,
            )
            for exported in profile.aws.export
        ),
        FileSpec(ITEM_GIT_CREDENTIALS, CREDENTIALS_PATH, PRIVATE_FILE),
        FileSpec(ITEM_GIT_CONFIG, CREDENTIAL_CONFIG_PATH, PRIVATE_FILE),
        *(
            FileSpec(item_of_path(path), path, PRIVATE_FILE)
            for path in identity_paths(profile)
        ),
    ]
    if profile.github.gh:
        files.append(FileSpec(ITEM_GH_HOSTS, GH_HOSTS_PATH, PRIVATE_FILE))
    if profile.aws.profiles:
        files.append(FileSpec(ITEM_AWS_CONFIG, AWS_CONFIG_PATH, PRIVATE_FILE))
    files.append(
        FileSpec(
            ITEM_SETTINGS,
            CLAUDE_SETTINGS_PATH,
            SHARED_FILE,
            SHARED_DIRECTORY,
            root=True,
        )
    )
    if profile.setup is not None:
        files.append(
            FileSpec(
                ITEM_SETUP, SETUP_CONTAINER_PATH, RUNNABLE_FILE, RUNNABLE_DIRECTORY
            )
        )
    return tuple(files)


def rendered_texts(
    profile: Profile, settings_text: str, *, setup_text: str | None = None
) -> dict[str, str]:
    """The text of each managed file that holds no secret, by path.

    `setup_text` is the text of the profile's setup script; a profile that names one
    has its delivered copy checked against it, and a caller that gives none skips that
    compare, as it does for every file it has no text for.

    Raises:
        gd_kit.profile.model.RenderError: the profile cannot be written as text.
    """
    texts = {
        CREDENTIAL_CONFIG_PATH: render_credential_config(profile),
        **render_identity(profile),
        CLAUDE_SETTINGS_PATH: settings_text,
    }
    if profile.aws.profiles:
        texts[AWS_CONFIG_PATH] = render_aws_config(profile)
    if setup_text is not None:
        texts[SETUP_CONTAINER_PATH] = setup_text
    return texts


@dataclass(frozen=True)
class FileCheck:
    """A file exists, is not empty, has its mode and its directory's, and holds its
    text."""

    item: str
    path: str
    mode: int
    dir_mode: int | None = None
    text: str | None = None

    def run(self, container: ContainerRunner) -> str | None:
        done = container(
            [
                "sh",
                "-c",
                _CHECK_FILE_SCRIPT,
                "check",
                self.path,
                f"{self.mode:o}",
                "-" if self.dir_mode is None else f"{self.dir_mode:o}",
                "-" if self.text is None else "text",
            ],
            self.text,
        )
        if done.returncode == 0:
            return None
        return _FILE_PROBLEMS.get(done.returncode, exited(done.returncode))


@dataclass(frozen=True)
class GhCheck:
    """One line `GH_HOSTS_AWK` prints: `gh-account <name>`, or `gh-active <name>`."""

    item: str
    line: str
    problem: str

    def run(self, container: ContainerRunner) -> str | None:
        done = container(["sh", "-c", _GH_SCRIPT, "check", self.line, GH_HOSTS_AWK])
        return None if done.returncode == 0 else self.problem


@dataclass(frozen=True)
class GitStoreCheck:
    """The container's git store answers for one account with no VS Code attached."""

    item: str
    host: str
    username: str

    def run(self, container: ContainerRunner) -> str | None:
        query = f"protocol=https\nhost={self.host}\nusername={self.username}\n\n"
        done = container(["sh", "-c", _GIT_STORE_SCRIPT], query)
        return (
            None
            if done.returncode == 0
            else "is not answered by the container's git store"
        )


@dataclass(frozen=True)
class GitconfigCheck:
    """The identity include is the last thing in `~/.gitconfig`, exactly once."""

    item: str = ITEM_GIT_INCLUDE

    def run(self, container: ContainerRunner) -> str | None:
        try:
            current = read_file(container, GITCONFIG_PATH, missing_ok=True)
            managed = ensure_identity_include(current)
        except (GitConfigError, CollectError) as error:
            return str(error)
        if managed == current:
            return None
        if IDENTITY_BEGIN_MARKER not in current:
            return "is missing from ~/.gitconfig"
        return "is not the last thing in ~/.gitconfig"


@dataclass(frozen=True)
class BundleCheck:
    """The commands of one bundle are in the container exactly when the profile selects
    it.

    The item says which: `bundle <name>` for a selected bundle, whose commands are
    expected, and `no bundle <name>` for one that is not, whose commands are expected to
    be absent. A problem names each command that is not as expected.
    """

    name: str
    commands: tuple[str, ...]
    selected: bool

    @property
    def item(self) -> str:
        return f"bundle {self.name}" if self.selected else f"no bundle {self.name}"

    def run(self, container: ContainerRunner) -> str | None:
        done = container(["sh", "-c", _BUNDLE_PROBE_SCRIPT, "check", *self.commands])
        if done.returncode == NO_LOGIN_SHELL_STATUS:
            return NO_LOGIN_SHELL
        if done.returncode != 0:
            return exited(done.returncode)
        found = {
            line.removeprefix(_FOUND)
            for line in done.stdout.splitlines()
            if line.startswith(_FOUND)
        }
        wrong = tuple(
            command for command in self.commands if (command in found) != self.selected
        )
        if not wrong:
            return None
        quoted = ", ".join(f"'{command}'" for command in wrong)
        verb = "is" if len(wrong) == 1 else "are"
        if self.selected:
            return (
                f"{quoted} {verb} not in the container and the profile selects the "
                "bundle"
            )
        return (
            f"{quoted} {verb} in the container and the profile does not select the "
            "bundle"
        )


def bundle_checks(profile: Profile) -> tuple[Check, ...]:
    """The probe of every bundle, in the canonical order: the selected ones for their
    commands to be there and the rest for theirs to be absent. Every bundle is asked
    whole."""
    return tuple(
        BundleCheck(name, BUNDLE_COMMANDS[name], name in profile.bundles)
        for name in BUNDLES
    )


def declared_checks(
    profile: Profile, settings_text: str, *, setup_text: str | None = None
) -> tuple[Check, ...]:
    """Every check the profile asks for.

    `setup_text` is the text of the profile's setup script, for the check of its
    delivered copy; a caller that gives none skips that compare, as `rendered_texts`
    does.

    Raises:
        hostcreds.HostCredsError: a secret or an AWS profile name is not safe in a path.
        gd_kit.profile.model.RenderError: the profile cannot be written as text.
    """
    texts = rendered_texts(profile, settings_text, setup_text=setup_text)
    checks: list[Check] = [
        FileCheck(file.item, file.path, file.mode, file.dir_mode, texts.get(file.path))
        for file in declared_files(profile)
    ]
    checks.append(GitconfigCheck())
    checks += [
        GitStoreCheck(git_store_item(username), GITHUB_HOST, username)
        for username in git_usernames(profile)
    ]
    if profile.github.gh:
        checks += [
            GhCheck(
                gh_sign_in_item(account.username),
                f"gh-account {account.username}",
                "is missing",
            )
            for account in profile.github.accounts
        ]
        checks.append(
            GhCheck(
                ITEM_GH_ACTIVE,
                f"gh-active {profile.github.default}",
                "is not the profile's default account",
            )
        )
    return tuple(checks)


def run_checks(
    checks: tuple[Check, ...], container: ContainerRunner
) -> tuple[tuple[str, ...], tuple[Finding, ...]]:
    """The items that passed and the findings of those that did not, each in the order
    given."""
    passed: list[str] = []
    findings: list[Finding] = []
    for check in checks:
        problem = check.run(container)
        if problem is None:
            passed.append(check.item)
        else:
            findings.append(Finding(check.item, problem))
    return tuple(passed), tuple(findings)
