"""The git sign-in of a CI runner: the credential file a profile's push reads, made from
one token.

A push writes the container's `~/.git-credentials` from what this machine's credential
helper says for each account of the profile (`gitcreds.resolve_profile_accounts`). A CI
runner has no keychain and no helper, so a job that builds a profile has to sign git in
first, and `sign_in` does that from one token, the one GitHub Actions gives the job:

- the token is written to one place, `~/.git-credentials`, in the format git's `store`
  helper reads, for each account the profile names (`profile_checks.git_usernames`), so
  `git credential fill` answers for any of them;
- git is then pointed at that file with `git config --global credential.helper store`, a
  command that is given no token: not on its command line, not on its standard input,
  and not in its environment, from which every variable that holds the token is left
  out;
- the file is created private to the runner user and is never overwritten, and a failed
  `git config` removes it again, so a run leaves either a whole sign-in or nothing;
- it signs in a fresh runner and nothing else. Outside GitHub Actions it refuses, since
  on a developer's machine it would replace the credentials the machine already keeps.

The token comes from standard input (`read_token`), never an argument, and no message
here repeats it. Every command runs through an injected runner (`hostcreds.Runner`), so
the module is tested with no git on the path.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TextIO

from gd_kit.profile import Profile
from gd_kit.profile.render_git import CREDENTIALS_PATH, GITHUB_HOST

from devcontainer_config import gitcreds, hostcreds
from devcontainer_config.profile_checks import git_usernames

# What GitHub Actions sets on every step of a job: this variable, to this value.
RUNNER_VARIABLE = "GITHUB_ACTIONS"
RUNNER_VALUE = "true"

# The command that makes git read `~/.git-credentials`, which is where `store` looks by
# default.
STORE_HELPER_ARGV = ("git", "config", "--global", "credential.helper", "store")

# Readable and writable by the runner user alone: the file holds a token.
PRIVATE_FILE_MODE = 0o600

_ONE_WORD = re.compile(r"\S+")


class SignInError(Exception):
    """A refusal or a failure of the sign-in, named without the token."""


@dataclass(frozen=True)
class SignIn:
    """What a sign-in wrote: the credential file, and the accounts it holds a credential
    for."""

    path: Path
    usernames: tuple[str, ...]


def read_token(stream: TextIO) -> str:
    """The text of `stream` less one trailing newline, so `echo` and `printf` both
    work."""
    return stream.read().removesuffix("\n")


def sign_in_this_runner(
    profile: Profile, stream: TextIO, runner: hostcreds.Runner
) -> SignIn:
    """`sign_in` for the process that runs this: the token on `stream`, this user's home
    folder and this process's environment, which is where a runner says what it is."""
    return sign_in(
        profile, read_token(stream), home=Path.home(), environ=os.environ, runner=runner
    )


def sign_in(
    profile: Profile,
    token: str,
    *,
    home: Path,
    environ: Mapping[str, str],
    runner: hostcreds.Runner,
) -> SignIn:
    """Write `token` as the credential of each account of `profile`, and point git at
    the file.

    `environ` is the environment of the run: it says whether this is a GitHub Actions
    runner, and it is what `git config` runs with once every value that holds `token` is
    taken out of it.

    Raises:
        SignInError: this is not a GitHub Actions runner, `token` is not one word of
            printable characters, the credential file exists already or cannot be
            written, or `git config` failed. Nothing is left behind when it does.
    """
    if environ.get(RUNNER_VARIABLE) != RUNNER_VALUE:
        raise SignInError(
            f"{RUNNER_VARIABLE} is not {RUNNER_VALUE!r}, so this is not a GitHub "
            "Actions runner "
            "and git is not signed in. The target signs a fresh runner in and replaces "
            "nothing "
            "on a machine that keeps its own credentials. Run it from a workflow step."
        )
    if not token.isprintable() or _ONE_WORD.fullmatch(token) is None:
        raise SignInError(
            "the token read on stdin is not one word of printable characters: it is "
            "empty, or it "
            "has a space or a line break in it. Give the token alone on stdin, then "
            "retry."
        )
    usernames = git_usernames(profile)
    accounts = [gitcreds.Account(username, token) for username in usernames]
    target = home / CREDENTIALS_PATH
    _create(target, gitcreds.render_credentials(GITHUB_HOST, accounts))
    try:
        _point_git_at_the_store(runner, environ, token)
    except SignInError:
        target.unlink()
        raise
    return SignIn(target, usernames)


def _create(target: Path, document: str) -> None:
    """Create `target` private to this user, holding `document`; an existing file is an
    error."""
    try:
        descriptor = os.open(
            target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, PRIVATE_FILE_MODE
        )
    except FileExistsError as error:
        raise SignInError(
            f"{target} exists already, and a sign-in never replaces a credential file. "
            "A fresh "
            "runner has none, so this is a runner that was signed in before or a "
            "machine with "
            "credentials of its own."
        ) from error
    except OSError as error:
        raise SignInError(
            f"cannot create {target}: {error.strerror or error}"
        ) from error
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(document)
    except OSError as error:
        target.unlink()
        raise SignInError(
            f"cannot write {target}: {error.strerror or error}"
        ) from error


def _point_git_at_the_store(
    runner: hostcreds.Runner, environ: Mapping[str, str], token: str
) -> None:
    """Run `git config --global credential.helper store`, with no value of `environ`
    that holds `token`."""
    clean = {name: value for name, value in environ.items() if token not in value}
    try:
        done = runner(list(STORE_HELPER_ARGV), None, env=clean)
    except FileNotFoundError as error:
        raise SignInError(
            "git is not on PATH, so it cannot be pointed at the credential file. "
            "Install git on "
            "the runner, then retry."
        ) from error
    if done.returncode != 0:
        raise SignInError(
            f"'{' '.join(STORE_HELPER_ARGV)}' exited "
            f"{done.returncode}: {done.stderr.strip()}"
        )
