"""Which acting targets accept a profile with unsaved changes, read from the recipes
themselves.

A container records the ref its profile was built from, so a target that builds or
pushes from the profile file refuses a profile with uncommitted changes or commits that
are not pushed, unless `ALLOW_UNSAVED=1`. A target that only acts on a container that
exists reads nothing from the file, and accepts one: stopping a container, or removing
it, must not need `ALLOW_UNSAVED=1`, and must not reach for `ALLOW_UNPUSHED=1` either,
which skips the unpushed-work guard that a removal is there to run.

The Makefile says it in one place per target, the flag `profile-resolve` is given. `make
-n` prints a recipe without running it, so each case reads that flag for one target and
reaches no docker, no profile and no git. The two lists below are every acting target,
so a new one has to be put on one of them before the cases pass, and the case that
checks that comes first.
"""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

import pytest
from acting_targets import ACTING_TARGETS
from devcontainer_config.repo import find_root
from docker_stub import run

FLAG = "--allow-unsaved"
PROFILE = "demo"

# The targets that act on a container that exists, or on the profile's accounts, and
# read nothing from the file the container was built from.
ACCEPT_AN_UNSAVED_PROFILE = (
    "start",
    "stop",
    "restart",
    "check",
    "clean",
    "reopen",
    "exec",
    "vscode-server",
    "creds-init",
    "verify-container",
    "profile-diff",
    "ci-git-credentials",
)

# The targets that build, rebuild or push from the file, so that what the container
# records is what the file says.
REFUSE_AN_UNSAVED_PROFILE = (
    "build",
    "up",
    "rebuild",
    "build-no-cache",
    "rebuild-no-cache",
    "push-creds",
)

# The acting targets that act on a profile file and select no container.
SELECT_NO_CONTAINER = ("profile-init", "profile-validate")

_RESOLVE = re.compile(r"profile-resolve([^)]*)\)")


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _flags_given_to_profile_resolve(target: str) -> list[str]:
    """What follows `profile-resolve` in the recipe of `target`, once for each run of
    it."""
    make = shutil.which("make")
    assert make is not None, (
        "make must be installed on the machine running this test suite"
    )
    environment = {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", "")}
    done = run(
        [make, "-n", "--no-print-directory", target, f"PROFILE={PROFILE}"],
        environment,
        cwd=_root(),
    )
    assert done.returncode == 0, f"make -n {target} failed: {done.stderr}"
    return [flag.strip() for flag in _RESOLVE.findall(done.stdout)]


def test_every_acting_target_is_on_exactly_one_of_the_lists() -> None:
    listed = [
        *ACCEPT_AN_UNSAVED_PROFILE,
        *REFUSE_AN_UNSAVED_PROFILE,
        *SELECT_NO_CONTAINER,
    ]

    assert sorted(listed) == sorted(ACTING_TARGETS)


@pytest.mark.parametrize("target", ACCEPT_AN_UNSAVED_PROFILE)
def test_a_target_that_only_acts_on_what_exists_accepts_an_unsaved_profile(
    target: str,
) -> None:
    flags = _flags_given_to_profile_resolve(target)

    assert flags, (
        f"the recipe of {target} no longer selects a profile through profile-resolve"
    )
    assert flags == [FLAG] * len(flags), (
        f"{target} must pass {FLAG} to profile-resolve: {flags}"
    )


@pytest.mark.parametrize("target", REFUSE_AN_UNSAVED_PROFILE)
def test_a_target_that_builds_or_pushes_refuses_an_unsaved_profile(target: str) -> None:
    flags = _flags_given_to_profile_resolve(target)

    assert flags, (
        f"the recipe of {target} no longer selects a profile through profile-resolve"
    )
    assert flags == [""] * len(flags), (
        f"{target} must not pass {FLAG} to profile-resolve: {flags}"
    )
