"""`make devcontainer-cli` installs the devcontainer CLI at one pinned version, for
every caller.

A build reads its configuration through the devcontainer CLI, so a CLI that moves under
a required check can change what the check builds with. One Makefile variable pins the
version, one target installs exactly that version, and every place that needs the CLI
asks the target: a developer after a build refused for the lack of it, and each job of
the three workflows that build.

The target is run for real over the real Makefile. A stand-in `npm` records what it is
asked and answers as the case says, and the installed CLI a real `npm` would have left
under the prefix is a script the case writes there, so what is observed is the argv
`npm` receives, what the target does with the version the installed CLI reports, and
what it tells the runner and the reader.

The install is into a folder the user owns (`DEVCONTAINER_CLI_PREFIX`, `~/.local` by
default), and a hosted runner's own global folder is not one, which is why the install
the workflows ran before needed `sudo` and this one does not.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pytest
from conftest import _makefile_text
from devcontainer_config.repo import find_root
from docker_stub import CommandStub, run
from workflow_steps import run_steps, workflow_names

TARGET = "devcontainer-cli"
PACKAGE = "@devcontainers/cli"

# The workflows that build a container, and so need the CLI.
BUILDING_WORKFLOWS = ("integration.yml", "azure-e2e.yml", "gcp-e2e.yml")

_PIN = re.compile(r"^DEVCONTAINER_CLI_VERSION\s*:?=\s*(\S+)\s*$", re.MULTILINE)
_EXACT_VERSION = re.compile(r"\d+\.\d+\.\d+")
_NPM_INSTALL = re.compile(r"\bnpm\s+(?:install|i)\b")


def _root() -> Path:
    return find_root(Path(__file__).resolve().parent)


def _pin() -> str:
    found = [match.group(1) for match in _PIN.finditer(_makefile_text())]
    assert len(found) == 1, (
        f"the Makefile must pin the CLI in one DEVCONTAINER_CLI_VERSION: {found}"
    )
    return found[0]


@dataclass
class Install:
    """One run of the target: a stand-in npm, a prefix, and the CLI an install would
    leave there."""

    root: Path
    npm: CommandStub
    prefix: Path
    github_path: Path
    home: Path

    def installed_cli_reports(self, version: str) -> None:
        """Leave the CLI a real `npm install` would have put under the prefix, as
        `version`."""
        executable = self.prefix / "bin" / "devcontainer"
        executable.parent.mkdir(parents=True, exist_ok=True)
        executable.write_text(
            f"#!{sys.executable}\nprint({version!r})\n",
            encoding="utf-8",
        )
        executable.chmod(0o755)

    def make(
        self, *arguments: str, with_npm: bool = True, github_path: bool = False
    ) -> RunResult:
        make = shutil.which("make")
        assert make is not None, (
            "make must be installed on the machine running this test suite"
        )
        path = (
            str(self.npm.executable.parent)
            if with_npm
            else str(self.root / "empty-path")
        )
        environment = {"PATH": path, "HOME": str(self.home)}
        if github_path:
            environment["GITHUB_PATH"] = str(self.github_path)
        done = run(
            [make, "--no-print-directory", "-C", str(_root()), *arguments],
            environment,
            cwd=_root(),
        )
        return RunResult(done.returncode, done.stdout, done.stderr)


@dataclass(frozen=True)
class RunResult:
    returncode: int
    stdout: str
    stderr: str


def _install(tmp_path: Path) -> Install:
    bin_dir = tmp_path / "stub-bin"
    bin_dir.mkdir()
    (tmp_path / "empty-path").mkdir()
    npm = CommandStub(
        tmp_path / "stub-state" / "npm", "npm", bin_dir / "npm", tmp_path / "timeline"
    )
    home = tmp_path / "home"
    home.mkdir()
    return Install(tmp_path, npm, tmp_path / "prefix", tmp_path / "github-path", home)


def _target(install: Install, *extra: str) -> tuple[str, ...]:
    return (TARGET, f"DEVCONTAINER_CLI_PREFIX={install.prefix}", *extra)


def test_one_variable_pins_the_cli_to_an_exact_version() -> None:
    assert _EXACT_VERSION.fullmatch(_pin()), f"{_pin()!r} is not an exact version"


def test_the_target_installs_the_pinned_version_under_the_prefix_and_says_so(
    tmp_path: Path,
) -> None:
    install = _install(tmp_path)
    install.installed_cli_reports(_pin())

    done = install.make(*_target(install))

    assert done.returncode == 0, done.stderr
    assert [call.argv for call in install.npm.calls()] == [
        ("install", "--global", "--prefix", str(install.prefix), f"{PACKAGE}@{_pin()}")
    ]
    assert "[DONE]" in done.stdout and _pin() in done.stdout, done.stdout


def test_the_target_needs_no_sudo(tmp_path: Path) -> None:
    make = shutil.which("make")
    assert make is not None, (
        "make must be installed on the machine running this test suite"
    )
    done = run(
        [make, "-n", "--no-print-directory", TARGET],
        {"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        cwd=_root(),
    )

    assert done.returncode == 0, done.stderr
    assert re.search(r"\bsudo\b", done.stdout) is None, done.stdout
    assert f'--prefix "{tmp_path}/.local"' in done.stdout, (
        "the default prefix is a folder under the user's home: " + done.stdout
    )


def test_a_runner_is_told_where_the_cli_is_through_github_path(tmp_path: Path) -> None:
    install = _install(tmp_path)
    install.installed_cli_reports(_pin())

    done = install.make(*_target(install), github_path=True)

    assert done.returncode == 0, done.stderr
    assert install.github_path.read_text(encoding="utf-8").splitlines() == [
        str(install.prefix / "bin")
    ]


def test_a_developer_is_told_to_put_the_folder_on_their_path(tmp_path: Path) -> None:
    install = _install(tmp_path)
    install.installed_cli_reports(_pin())

    done = install.make(*_target(install))

    assert done.returncode == 0, done.stderr
    assert str(install.prefix / "bin") in done.stdout, done.stdout
    assert "PATH" in done.stdout, done.stdout
    assert not install.github_path.exists()


def test_an_installed_cli_that_reports_another_version_fails_naming_both(
    tmp_path: Path,
) -> None:
    install = _install(tmp_path)
    install.installed_cli_reports("0.0.1")

    done = install.make(*_target(install), github_path=True)

    assert done.returncode != 0, done.stdout
    assert "0.0.1" in done.stderr and _pin() in done.stderr, done.stderr
    assert not install.github_path.exists(), (
        "a wrong version must not be put on the runner's path"
    )


def test_a_failed_install_fails_and_puts_nothing_on_the_path(tmp_path: Path) -> None:
    install = _install(tmp_path)
    install.npm.answer(returncode=1, stderr="npm failed: the registry did not answer")

    done = install.make(*_target(install), github_path=True)

    assert len(install.npm.calls()) == 1, "the install was never attempted"
    assert done.returncode != 0, done.stdout
    assert "the registry did not answer" in done.stderr, done.stderr
    assert not install.github_path.exists()


def test_a_machine_without_npm_is_refused_before_anything_is_installed(
    tmp_path: Path,
) -> None:
    install = _install(tmp_path)

    done = install.make(*_target(install), with_npm=False)

    assert done.returncode != 0, done.stdout
    assert "npm is not installed" in done.stderr, done.stderr
    assert "command not found" not in done.stderr, "the target says so, not the shell"
    assert not (install.prefix).exists()


@pytest.mark.parametrize("name", BUILDING_WORKFLOWS)
def test_a_job_that_builds_installs_the_cli_through_the_target_once(name: str) -> None:
    """Each job runs on a machine of its own, so each installs the CLI, once."""
    steps = run_steps(name)
    installing = Counter(
        job
        for job, step in steps
        if f"make {TARGET}" in [line.strip() for line in step["run"].splitlines()]
    )

    assert {job: installing[job] for job, _ in steps} == {job: 1 for job, _ in steps}, (
        f"{name} does not install the CLI once in each of its jobs: {dict(installing)}"
    )


@pytest.mark.parametrize("name", workflow_names())
def test_no_workflow_installs_a_package_with_npm_itself(name: str) -> None:
    offending = [
        step["run"] for _, step in run_steps(name) if _NPM_INSTALL.search(step["run"])
    ]

    assert offending == []


def test_the_build_names_the_target_where_it_asks_for_the_cli() -> None:
    script = (_root() / ".devcontainer" / "remote-docker" / "container.sh").read_text(
        encoding="utf-8"
    )

    asks = [
        line
        for line in script.splitlines()
        if 'rd_require_cmd "$DEVCONTAINER_CLI"' in line
    ]

    assert asks, (
        "container.sh no longer checks for the devcontainer CLI where this case looks"
    )
    for line in asks:
        assert f"make {TARGET}" in line, line
        assert "npm install" not in line, line
