"""Running `profile-push`, `profile-verify` and `profile-diff` against a container and a
Mac that are fakes: one runner for both machines, and a profile on disk to name.

The three commands reach two machines through `hostcreds.subprocess_runner`: the Mac,
for `git credential fill`, `gh auth token`, `security` and `aws`, and the container, for
`docker exec`. `Wire` is that one runner. A command that is `docker exec` runs in a
`FakeContainer`, which runs it as a real process against a home folder and an `/etc` in
a folder, and any other command is asked of a `FakeMac`, which answers each with a
sentinel generated for the run. A case reads back what each machine was asked, so it can
say where a sentinel may appear: in the standard input of the write that carries it, and
nowhere else.

`run_profile_command` starts the command the way a process does, in-process through
`cli.main`, in the checkout that holds the provider templates, and returns its exit code
and what it printed. An unknown subcommand is argparse's exit code 2, so a case written
before the command exists fails on its assertion about the exit code.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from devcontainer_config.repo import find_root
from gd_kit.profile.bundles import DEFAULT_BUNDLES
from gitfixtures import run_cli
from profile_push_support import Edit, FakeContainer, FakeMac, a_container, a_mac
from profile_support import changed, fixture_document, write_profile

ROOT = find_root(Path(__file__).resolve().parent)

# The container the commands are given, the user they act as, and the project the
# keychain items are named for: `repo.PROJECT_NAME`, which every container and keychain
# default is named for.
CONTAINER_ID = "cid-demo"
USER = "vscode"
ROOT_USER = "root"
PROJECT = "general-dev"

# The runner of the Mac side is read from here at call time.
_RUNNER = "devcontainer_config.hostcreds.subprocess_runner"

# What `DockerExec` puts between `docker exec` and the container: interactive, and the
# user.
_EXEC_FLAGS = ("-i", "-u")


@dataclass(frozen=True)
class DockerCall:
    """One `docker exec` the commands made: the container, the user and what ran
    inside."""

    container: str
    user: str
    inside: tuple[str, ...]
    stdin: str | None
    argv: tuple[str, ...]


class Wire:
    """A `hostcreds.Runner` for the Mac and for `docker exec` into one fake
    container."""

    def __init__(self, container: FakeContainer, mac: FakeMac) -> None:
        self.container = container
        self.mac = mac
        self.docker: list[DockerCall] = []

    def __call__(
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        if command[:2] != ("docker", "exec"):
            return self.mac(command, stdin, env=env)
        assert command[2:4] == _EXEC_FLAGS, (
            f"docker exec was not interactive and as a user: {command}"
        )
        user, container = command[4], command[5]
        inside = command[6:]
        self.docker.append(DockerCall(container, user, inside, stdin, command))
        return self.container(inside, stdin, root=user == ROOT_USER)

    def argv_text(self) -> str:
        """Every command line either machine was given, which holds no value."""
        return "\n".join(
            [" ".join(call.argv) for call in self.docker] + [self.mac.argv_text()]
        )


@dataclass(frozen=True)
class Machines:
    """A Mac and a container that agree on the sentinels, and the wire between them."""

    wire: Wire
    container: FakeContainer
    mac: FakeMac
    values: Mapping[str, str]

    def sentinels(self) -> list[str]:
        return list(self.values.values())


def machines(
    tmp_path: Path,
    *,
    bundles: Sequence[str] | None = DEFAULT_BUNDLES,
    installed: Sequence[str] | None = None,
    tool_ref: str = "",
) -> Machines:
    """The fixture profile's Mac, and an empty container that knows the tokens the Mac
    answers.

    The container records `bundles` (none at all for a container built before the record
    existed) and `tool_ref`, and holds the commands of the bundles it records, unless
    `installed` names others.
    """
    mac, values = a_mac(keychain_project=PROJECT)
    container = a_container(
        tmp_path / "container",
        values,
        bundles=bundles,
        installed=installed,
        tool_ref=tool_ref,
    )
    return Machines(Wire(container, mac), container, mac, values)


def profile_on_disk(tmp_path: Path, *edits: Edit, name: str = "demo") -> Path:
    """The fixture profile with each edit made, as
    `<tmp_path>/profiles/<name>/profile.json`."""
    return write_profile(
        tmp_path / "profiles", changed(fixture_document(), *edits), name
    )


def run_profile_command(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    wire: Wire,
    command: str,
    *arguments: str,
    profile_file: Path | None = None,
    container: str = CONTAINER_ID,
    user: str = USER,
) -> tuple[int, str, str]:
    """`cli <command> --profile-file ... --container ... --user ...`: the exit code,
    stdout, stderr.

    `arguments` go after the options the three commands share. A case that wants one of
    the shared options left out passes `profile_file=None` and gives its own list.
    """
    monkeypatch.setattr(_RUNNER, wire)
    options = (
        []
        if profile_file is None
        else [
            "--profile-file",
            str(profile_file),
            "--container",
            container,
            "--user",
            user,
        ]
    )
    code = run_cli(monkeypatch, ROOT, [command, *options, *arguments])
    captured = capsys.readouterr()
    return code, captured.out, captured.err
