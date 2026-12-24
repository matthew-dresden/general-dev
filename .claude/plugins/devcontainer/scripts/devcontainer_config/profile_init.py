"""Write a new profile as a copy of an existing one: `make profile-init PROFILE=<new>
FROM=<old>`.

A profile is one file in a folder of its own, `profiles/<name>/profile.json` under
`GD_PROFILES_DIR` (`docs/profiles.md`), and a new one starts as a copy of a profile that
works: the developer changes what differs, the accounts, the secrets, the AWS profiles
and the providers, and `make profile-validate PROFILE=<new>` says what this machine
still lacks. The copy is the whole of what is written. A profile holds names and never a
value, so the copy holds the same names its source did, and nothing is asked of this
machine's keychain, credential helper, `gh` or AWS.

The decisions are the ones the selection already makes, and this module adds none of its
own:

- The name of the new profile is checked by `profile_select.name_input_problems`, the
  one place a name is checked, before any path is built from it, so `../x`, `a/b` and
  `repo` never reach the file system.
- The source is read by `profile_select.locate`, so it has to exist under
  `GD_PROFILES_DIR` and be a valid profile, and `GD_PROFILES_DIR` has to be a clone of
  the profiles repository. A copy of a profile that is not valid would only hand its
  problems on.
- The folder is made with `mkdir`, which refuses a name that is taken, so a profile is
  never replaced or merged into, and two runs that race cannot both win.

The next step is to open a pull request in the profiles repository, since a container
records the git ref of its profile and a build refuses a profile that is not committed
and pushed.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from gd_kit.profile.redaction import quoted
from gd_kit.runner import Runner, subprocess_runner

from devcontainer_config import profile_select
from devcontainer_config.profile_select import PROFILE_FILENAME, PROFILES_FOLDER

# The variable that names the profile to copy; the new profile's name is `PROFILE`, as
# it is for every other target.
FROM_ENV = "FROM"

# The title of the pull request that adds a profile, which the profiles repository
# expects.
PULL_REQUEST_TITLE = "feat({name}): add the profile"


class ProfileInitError(RuntimeError):
    """A profile that cannot be created. The message says what is wrong and how to fix
    it."""


@dataclass(frozen=True)
class Created:
    """A profile `init_profile` wrote: its name, the profile it is a copy of, and its
    file."""

    name: str
    source: str
    path: Path

    def lines(self) -> tuple[str, ...]:
        """What the target prints: the file written, then the next step."""
        title = PULL_REQUEST_TITLE.format(name=self.name)
        return (
            f"created {self.path}, a copy of the profile {self.source}",
            f"next: edit it, run make profile-validate PROFILE={self.name}, then open "
            "a pull "
            f'request in the profiles repository titled "{title}"',
        )


def _taken(name: str, folder: Path) -> ProfileInitError:
    return ProfileInitError(
        f"ERROR: the profile {quoted(name)} already exists at {folder}\n"
        "profile-init never replaces a profile. Choose another name, or edit that "
        "profile in place."
    )


def _failed(action: str, where: Path, error: OSError) -> ProfileInitError:
    return ProfileInitError(
        f"ERROR: cannot {action} {where}: {error.strerror or error}\n"
        "Check that the profiles repository can be read and written, then run it again."
    )


def init_profile(
    *,
    profiles_dir: str | None,
    name: str | None,
    source: str | None,
    runner: Runner = subprocess_runner,
) -> Created:
    """Write `profiles/<name>/profile.json` as a copy of the profile `source`.

    Nothing is written unless every check passes, and a write that fails leaves no
    folder behind.

    Raises:
        ProfileInitError: the name is taken, or the folder or file cannot be written.
        profile_select.ProfileSelectError: the new name or the source is not set or not
            usable, `GD_PROFILES_DIR` is not usable or not a clone, or the source does
            not exist.
        gd_kit.profile.ProfileError: the source is not a valid profile.
    """
    problems = profile_select.name_input_problems(
        profile_select.PROFILE_ENV, name, profile_select.PURPOSE_CREATE
    )
    if problems or not name:  # the second test is what `problems` already says
        raise profile_select.ProfileSelectError("\n".join(problems))
    located = profile_select.locate(
        profiles_dir=profiles_dir,
        profile=source,
        variable=FROM_ENV,
        purpose=profile_select.PURPOSE_COPY,
        runner=runner,
    )
    try:
        text = located.path.read_bytes()
    except OSError as error:
        raise _failed("read", located.path, error) from error
    folder = located.root / PROFILES_FOLDER / name
    try:
        folder.mkdir()
    except FileExistsError as error:
        raise _taken(name, folder) from error
    except OSError as error:
        raise _failed("create", folder, error) from error
    path = folder / PROFILE_FILENAME
    try:
        path.write_bytes(text)
    except OSError as error:
        path.unlink(missing_ok=True)
        folder.rmdir()
        raise _failed("write", path, error) from error
    return Created(name=name, source=located.profile.name, path=path)


def init_from_environment(runner: Runner = subprocess_runner) -> Created:
    """`init_profile` for the `PROFILE`, `FROM` and `GD_PROFILES_DIR` the process
    holds."""
    environment = os.environ
    return init_profile(
        profiles_dir=environment.get(profile_select.PROFILES_DIR_ENV),
        name=environment.get(profile_select.PROFILE_ENV),
        source=environment.get(FROM_ENV),
        runner=runner,
    )
