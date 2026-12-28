"""Whether what a profile names is there on this machine.

`make profile-validate PROFILE=<name>` reports it. A push resolves every value on this
machine (`profile_push`) and stops at the first it cannot answer for. Readiness asks the
same questions first, all of them, and lists each one that fails with the command that
fixes it, so a developer repairs a machine in one pass and does not find the next
missing item one failed push at a time:

- each keychain secret the profile declares has its item in the keychain, holding a
  password;
- the git credential helper answers for each account that gets a credential;
- `gh` is signed in as each account, when the profile signs `gh` in;
- `aws` has a session for the profile it exports.

The profile is checked by the same functions the push resolves with, `gitcreds` and
`hostcreds`, so an item is ready exactly when a push would resolve it: a keychain item
is read with `hostcreds.resolve_keychain`, so one whose password is empty, which a push
refuses, is not ready. An answer that holds a value, a token, a password or a session,
is read in memory to see that it came and dropped, and nothing of it is printed: a line
names the item and what is wrong with it, and a message the helpers raise is never
repeated, since it may quote a command's output.

Every command runs through one injected `hostcreds.Runner`, so the suites fake it and no
test reaches a real keychain, credential helper, `gh` or `aws`. A command that is not
installed stops the check with a message that names it, because what it would have
reported is unknown and a list of missing items that leaves it out would be wrong.

The fix of a keychain item that is missing or empty is the `creds-init` target, which
selects the profile as a build does and refuses a folder that no commit touched,
which no override lifts: there is no ref to record. A profile only written has no
such commit, which is where every first profile starts, so the fix of an item says to
commit the folder first when none did (`folder_is_committed`, asked of git on its own
runner and never of the machine's helpers). A keychain that would not answer the read
is not repaired by storing a value, so its fix is to unlock it or allow the access and
run the check again. A keychain that gave no answer within the deadline of a command
(`hostcreds.COMMAND_TIMEOUT_ENV_VAR`), and one whose answer is not UTF-8 text, which a
push cannot read, are reported as that read is, each with a line of its own.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from gd_kit.launch import PROGRAM_NOT_FOUND, CompletedProcess
from gd_kit.profile.model import Profile
from gd_kit.profile.render_git import GITHUB_HOST
from gd_kit.runner import CommandError
from gd_kit.runner import Runner as GitRunner
from gd_kit.runner import run as run_command

from devcontainer_config import gitcreds, hostcreds, repo
from devcontainer_config.profile_checks import (
    ITEM_SETUP,
    aws_export_item,
    gh_sign_in_item,
    git_store_item,
    git_usernames,
    secret_item,
)
from devcontainer_config.profile_select import PROFILES_FOLDER

# What `git rev-parse --verify --quiet` exits with for a revision that does not exist,
# which for HEAD is a repository with no commit; any other failure is git's own.
_NO_SUCH_REVISION = 1

# How a profile's gh sign-in and git credential are repaired. `gh auth login` stores the
# token `gh` answers with, and the git credential helper stores the one `git credential
# fill` answers with, so one sign-in repairs both.
_LOGIN = "gh auth login --hostname {host}"


class ReadinessError(RuntimeError):
    """A readiness check that cannot be made. The message says what is wrong and how to
    fix it."""


@dataclass(frozen=True)
class Missing:
    """One item this machine lacks: its name, what is wrong, and the command that fixes
    it."""

    item: str
    problem: str
    fix: str

    @property
    def line(self) -> str:
        return f"MISSING {self.item}: {self.problem}. Fix: {self.fix}"


@dataclass(frozen=True)
class Readiness:
    """What the check found: the items that are there, and every item that is not."""

    ready: tuple[str, ...]
    missing: tuple[Missing, ...]

    @property
    def ok(self) -> bool:
        return not self.missing

    def ready_lines(self) -> tuple[str, ...]:
        return tuple(f"READY {item}" for item in self.ready)

    def missing_lines(self) -> tuple[str, ...]:
        return tuple(missing.line for missing in self.missing)


@dataclass(frozen=True)
class Problem:
    """What is wrong with one item, and the command or step that repairs that.

    The fix belongs to the problem and not to the item: a keychain item that is missing
    is stored by `creds-init`, and one the keychain would not answer for is not.
    """

    text: str
    fix: str


@dataclass(frozen=True)
class Probe:
    """One question put to this machine: the item it is about, and how to ask.

    `ask` runs the question through the runner it is given and returns what is wrong
    with the item and how to repair it, or None when the item is there. What it returns
    names the item and never holds a value.
    """

    item: str
    ask: Callable[[hostcreds.Runner], Problem | None]


def creds_init_fix(profile: str, *, committed: bool) -> str:
    """The fix of a keychain item: the `creds-init` target, after a commit holds the
    folder.

    `committed` is whether a commit touched the profile's folder
    (`folder_is_committed`).
    """
    command = f"make creds-init PROFILE={profile}"
    if committed:
        return command
    return (
        f"commit {PROFILES_FOLDER}/{profile}/ (a folder that no commit touched cannot "
        "be "
        f"selected), then run {command}"
    )


def _keychain_probe(
    spec: hostcreds.CredentialSpec, profile: str, *, committed: bool
) -> Probe:
    service = spec.labels[hostcreds.KEYCHAIN_SERVICE_LABEL]
    account = spec.labels.get(hostcreds.KEYCHAIN_ACCOUNT_LABEL)
    where = f'service "{service}"'
    if account is not None:
        where += f', account "{account}"'

    store = creds_init_fix(profile, committed=committed)
    unanswered = (
        "unlock the keychain or allow the access, then run "
        f"{hostcreds.make_command('profile-validate', profile)} again"
    )

    def ask(runner: hostcreds.Runner) -> Problem | None:
        try:
            # The credential it returns holds the password and is not bound, so it is
            # dropped here.
            hostcreds.resolve_keychain(spec, runner)
        except hostcreds.EmptyValueError:
            return Problem(
                f"the keychain item with {where} holds an empty password", store
            )
        except hostcreds.CommandTimedOutError as timed_out:
            return Problem(
                f"the keychain did not answer for the item with {where} within "
                f"{timed_out.seconds:g} seconds "
                f"(set {hostcreds.COMMAND_TIMEOUT_ENV_VAR} to wait longer)",
                unanswered,
            )
        except hostcreds.UndecodableOutputError:
            return Problem(
                f"the keychain answered for the item with {where} in text that is not "
                "UTF-8, which a push cannot read either",
                unanswered,
            )
        except hostcreds.CommandFailedError as failed:
            if failed.returncode == hostcreds.KEYCHAIN_ITEM_NOT_FOUND_STATUS:
                return Problem(f"the keychain holds no item with {where}", store)
            return Problem(
                f"the keychain would not say whether the item with {where} is there "
                f"(status {failed.returncode}; a locked keychain or an access prompt "
                "that was denied can do that)",
                unanswered,
            )
        return None

    return Probe(secret_item(spec.name), ask)


def _git_probe(host: str, username: str) -> Probe:
    fix = f"{_LOGIN.format(host=host)}, signing in as {username}"

    def ask(runner: hostcreds.Runner) -> Problem | None:
        try:
            gitcreds.resolve_profile_accounts(host, [username], runner)
        except gitcreds.GitCredsError:
            return Problem(
                "the git credential helper of this machine has no credential on "
                f"{host}",
                fix,
            )
        return None

    return Probe(git_store_item(username), ask)


def _gh_probe(host: str, username: str) -> Probe:
    fix = f"{_LOGIN.format(host=host)}, signing in as {username}"

    def ask(runner: hostcreds.Runner) -> Problem | None:
        try:
            gitcreds.resolve_gh_token(host, username, runner)
        except gitcreds.GitCredsError:
            return Problem(f"gh is not signed in on {host}", fix)
        return None

    return Probe(gh_sign_in_item(username), ask)


def _aws_probe(spec: hostcreds.CredentialSpec) -> Probe:
    profile = spec.labels[hostcreds.AWS_PROFILE_LABEL]
    fix = f"aws sso login --profile {profile}"

    def ask(runner: hostcreds.Runner) -> Problem | None:
        try:
            hostcreds.resolve(spec, runner)
        except hostcreds.HostCredsError:
            return Problem("aws has no valid session for the profile", fix)
        return None

    return Probe(aws_export_item(profile), ask)


def _setup_probe(profile_dir: Path, name: str) -> Probe:
    """Whether the profile folder holds the setup script the profile names.

    The file is read the way a push reads it, as UTF-8 text, so what is not ready here
    is not ready for a push either. No command is run: this question is of the folder,
    not of the machine's helpers, which is why the runner passes unused.
    """
    path = profile_dir / name
    folder = f"{PROFILES_FOLDER}/"
    fix = f"write the script at {folder}<name>/{name}, beside profile.json"

    def ask(runner: hostcreds.Runner) -> Problem | None:
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return Problem(f"the profile folder holds no {name}", fix)
        except IsADirectoryError:
            return Problem(f"{name} in the profile folder is a folder, not a file", fix)
        except OSError as error:
            return Problem(
                f"the setup script cannot be read: {error.strerror or error}", fix
            )
        except UnicodeDecodeError:
            return Problem(
                f"the setup script at {folder}<name>/{name} is not UTF-8 text, which a "
                "push cannot deliver",
                fix,
            )
        if not text:
            return Problem(f"the setup script at {folder}<name>/{name} is empty", fix)
        return None

    return Probe(ITEM_SETUP, ask)


def probes(
    profile: Profile, *, committed: bool, profile_dir: Path | None = None
) -> tuple[Probe, ...]:
    """Every question the profile asks of this machine, in the order a push resolves
    them.

    `committed` is whether a commit touched the profile's folder, which decides the fix
    of a keychain item (`creds_init_fix`). `profile_dir` is the folder of the profile,
    which the setup script of a profile that names one is looked for in; a profile that
    names one with no folder given is refused.

    Raises:
        ReadinessError: the profile names a setup script and no folder was given.
        hostcreds.HostCredsError: the profile's secrets cannot be read as credentials.
    """
    if profile.setup is not None and profile_dir is None:
        raise ReadinessError(
            f"ERROR: the profile names the setup script {profile.setup}: give the "
            "check the profile folder to look for it in"
        )
    specs = hostcreds.specs_from_profile(profile, repo.PROJECT_NAME)
    asked = [
        _keychain_probe(spec, profile.name, committed=committed)
        for spec in specs
        if spec.source == hostcreds.SOURCE_KEYCHAIN
    ]
    asked += [_git_probe(GITHUB_HOST, username) for username in git_usernames(profile)]
    if profile.github.gh:
        asked += [
            _gh_probe(GITHUB_HOST, account.username)
            for account in profile.github.accounts
        ]
    asked += [
        _aws_probe(spec) for spec in specs if spec.source == hostcreds.SOURCE_AWS_EXPORT
    ]
    if profile.setup is not None and profile_dir is not None:
        asked.append(_setup_probe(profile_dir, profile.setup))
    return tuple(asked)


def _installed(runner: hostcreds.Runner) -> hostcreds.Runner:
    """`runner`, with a command that is not installed turned into the one named failure.

    The helpers behind a probe each turn a missing command into their own message, and a
    probe would report it as a missing item with a fix that cannot work until the
    command is installed.
    """

    def run(
        argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> CompletedProcess[str]:
        try:
            return runner(argv, stdin) if env is None else runner(argv, stdin, env=env)
        except PROGRAM_NOT_FOUND as error:
            raise ReadinessError(
                f"ERROR: the command {argv[0]!r} is not on PATH, so this machine "
                "cannot be asked "
                "what the profile names\nInstall it, then run the check again."
            ) from error

    return run


def check(
    profile: Profile,
    runner: hostcreds.Runner,
    *,
    committed: bool,
    profile_dir: Path | None = None,
) -> Readiness:
    """Ask this machine every question the profile puts, and report every item that is
    missing.

    `committed` is whether a commit touched the profile's folder
    (`folder_is_committed`). `profile_dir` is the folder of the profile, which the
    setup script of a profile that names one is looked for in.

    Raises:
        ReadinessError: a command the check needs is not installed, or the profile
            names a setup script and no folder was given.
        hostcreds.HostCredsError: the profile's secrets cannot be read as credentials.
    """
    run = _installed(runner)
    ready: list[str] = []
    missing: list[Missing] = []
    for probe in probes(profile, committed=committed, profile_dir=profile_dir):
        problem = probe.ask(run)
        if problem is None:
            ready.append(probe.item)
        else:
            missing.append(Missing(probe.item, problem.text, problem.fix))
    return Readiness(tuple(ready), tuple(missing))


def _git(runner: GitRunner, root: Path, *args: str) -> CompletedProcess[str]:
    """`git -C <root> <args>`; a git that is not installed is the one named failure."""
    try:
        return run_command(runner, ["git", "-C", str(root), *args])
    except CommandError as error:
        raise ReadinessError(
            f"{error}\nThe profiles repository cannot be asked whether the profile is "
            "committed without it. Install it, then run the check again."
        ) from error


def _git_failed(done: CompletedProcess[str]) -> ReadinessError:
    lines = done.stderr.strip().splitlines()
    return ReadinessError(
        "ERROR: git cannot read the profiles repository: "
        f"{lines[0] if lines else 'no message'}\n"
        "Whether the profile is committed decides the fix of a keychain item. Fix the "
        "repository, then run the check again."
    )


def folder_is_committed(root: Path, name: str, runner: GitRunner) -> bool:
    """Whether a commit of the profiles repository at `root` touched `profiles/<name>/`.

    A repository that holds no commit at all has none that touched it, which is where
    the first profile starts. `rev-list` is plumbing, so what `log.showSignature` or a
    pager is set to does not change what it prints.

    Raises:
        ReadinessError: git is not installed, or cannot read the repository.
    """
    head = _git(runner, root, "rev-parse", "--verify", "--quiet", "HEAD")
    if head.returncode == _NO_SUCH_REVISION:
        return False
    if head.returncode != 0:
        raise _git_failed(head)
    touched = _git(
        runner, root, "rev-list", "-1", "HEAD", "--", f"{PROFILES_FOLDER}/{name}/"
    )
    if touched.returncode != 0:
        raise _git_failed(touched)
    return bool(touched.stdout.strip())
