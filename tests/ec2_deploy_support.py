"""An EC2 instance in a disposable checkout, and the recipes that reach it, run end to
end over stand-ins for the two commands that talk to a cloud.

`make instance-deploy` is a chain of processes: make, the scripts of `remote-docker`,
the Python modules they call, and `terragrunt` and `aws` at the end of it. A fault of
that chain sits between two of its links (a variable one link exports and the next
reads), so a suite that reads a recipe's text, or runs one link alone, cannot see it.
This module runs the whole chain:

- The checkout is a git repository that holds the files a deploy runs, one EC2 instance
  directory and the shared `root.hcl` its state bucket is named from. Its `HOME` is a
  folder of the case's own, so the per-instance id store and the certificate material
  (`~/.docker/certs/<name>`) belong to the case and to no machine.
- `terragrunt` and `aws` are stand-ins first on PATH, built on
  `docker_stub.CommandStub`: each call is recorded in order and answers come from rules.
  A call no rule names fails with a status of its own, so an `aws` call the case did not
  expect is an error and never a silent success, and no run can reach a cloud.
- `docker` is the kit's stand-in, which answers that no docker context exists.
- Everything else runs for real: the Makefile, the scripts, the resolver, the id store,
  the certificate authority, the instance status probe and the transport that installs
  the TLS material.

The guard: no argument of any `aws` or `terragrunt` call may be a placeholder, which is
anything `PLACEHOLDER` matches (`<ec2-instance-id>`, `<region>`). A placeholder is text
a document uses to say "put a value here"; a command that is given one was handed a
value nobody chose. Every run of the harness ends with that check, so a case cannot
leave it out, and `placeholder_calls` is what the check asks.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from build_support import LOCAL_CONTEXT, ORIGIN_URL, SHELL_ENV, checkout, ec2_settings
from conftest import _synthetic_account_id, _synthetic_instance_id
from docker_stub import Call, CommandStub, StubKit, run
from profile_select_support import git
from python_stand_in import CLI_MODULE, StandInPython

# The module `make connect-start` ends by running `open` of.
FORWARDS_MODULE = "devcontainer_config.forwards"

_ROOT = Path(__file__).resolve().parents[1]

# The shared state backend every instance directory includes, copied into the checkout
# because the init probe composes the bucket name from it.
_ROOT_HCL = Path("remote-instances") / "root.hcl"

# The commands that reach a cloud, each a stand-in in `Clouds.bin_dir`.
CLOUD_COMMANDS = ("aws", "terragrunt")

# Text a document uses to say "a value goes here": `<ec2-instance-id>`, `<region>`,
# `<INSTANCE_ID>`. A word between angle brackets, in any case, with digits (the `2` of
# `ec2`), hyphens and underscores after the first letter. A shell expansion (a dollar
# sign and a brace or parenthesis) is no placeholder: a script sent to an instance
# holds them for its own shell.
PLACEHOLDER = re.compile(r"<[A-Za-z][A-Za-z0-9_-]*>")

# The status of a call that no rule of a stand-in answers: neither a success nor a
# status the real tools use, so a call the case did not expect reads as the failure it
# is.
UNANSWERED = 97

# What `terragrunt plan` prints for a plan of additions only: the apply hint the recipe
# requires as proof that the plan ran, and the line its replacement guard reads.
PLAN_OUTPUT = (
    "Plan: 13 to add, 0 to change, 0 to destroy.\n\n"
    "Saved the plan to: tfplan.deploy\n\n"
    "To perform exactly these actions, run the following command to apply:\n"
    '    terraform apply "tfplan.deploy"\n'
)

# An EC2 instance directory the way the resolver reads one: a Terragrunt file that
# includes the shared root and none of the azure or gcp envcommon files.
INSTANCE_HCL = 'include "root" {\n  path = find_in_parent_folders("root.hcl")\n}\n'

# What the stand-in `aws` answers for the probes of a deploy. The status probe reports
# the TLS material as already published: publishing is a flow of its own, which names
# no instance id on the wire.
_PUBLISHED = {"Parameters": [{"Name": "/devcontainer/published"}]}
_STARTED = {"Command": {"CommandId": "command-id"}}
_INSTALLED = {
    "Status": "Success",
    "StandardOutputContent": "",
    "StandardErrorContent": "",
}


def placeholder_calls(calls: list[tuple[str, Call]]) -> list[tuple[str, Call]]:
    """The calls among `calls` that were given a placeholder as an argument."""
    return [
        (command, call)
        for command, call in calls
        if any(PLACEHOLDER.search(argument) for argument in call.argv)
    ]


def value_after(call: Call, flag: str) -> str:
    """The argument that follows `flag` in `call`, which holds it exactly once."""
    positions = [at for at, word in enumerate(call.argv) if word == flag]
    assert len(positions) == 1, f"{flag} is not given exactly once: {call.line}"
    return call.argv[positions[0] + 1]


class Clouds:
    """The stand-ins for `aws` and `terragrunt`, with one timeline across both."""

    def __init__(self, root: Path) -> None:
        self.bin_dir = root / "cloud-bin"
        self.bin_dir.mkdir()
        state = root / "cloud-state"
        state.mkdir()
        self._timeline = state / "timeline.jsonl"
        self._stubs = {
            name: CommandStub(state / name, name, self.bin_dir / name, self._timeline)
            for name in CLOUD_COMMANDS
        }
        for name, stub in self._stubs.items():
            stub.answer(
                returncode=UNANSWERED,
                stderr=f"{name} stand-in: no answer is declared for this call\n",
            )

    @property
    def aws(self) -> CommandStub:
        return self._stubs["aws"]

    @property
    def terragrunt(self) -> CommandStub:
        return self._stubs["terragrunt"]

    def timeline(self) -> list[tuple[str, Call]]:
        """Every call of both stand-ins in the order it was made, with the command's
        name."""
        if not self._timeline.exists():
            return []
        done: list[tuple[str, Call]] = []
        for entry in self._timeline.read_text(encoding="utf-8").splitlines():
            document = json.loads(entry)
            command: str = document["command"]
            done.append((command, self._stubs[command].calls()[document["number"] - 1]))
        return done

    def calls(self, command: str, *tokens: str) -> list[Call]:
        """The calls of `command` whose argv holds `tokens` in that order."""
        found = []
        for name, call in self.timeline():
            if name != command:
                continue
            position = 0
            for token in tokens:
                if token not in call.argv[position:]:
                    break
                position = call.argv.index(token, position) + 1
            else:
                found.append(call)
        return found


@dataclass(frozen=True)
class Identity:
    """What the case chose for the instance: its name, its id, and where it runs."""

    name: str
    instance_id: str
    account: str
    region: str
    profile: str


class Ec2Deploy:
    """One EC2 instance directory in a disposable checkout, and the runs over it.

    The stand-in `aws` answers the calls of a converging deploy and the stand-in
    `terragrunt` a plan of thirteen additions and, as its output, the id
    `identity.instance_id`. A case about another answer writes its rule afterwards
    (`self.clouds.aws.answer(...)`): the rule written last that matches wins.
    """

    def __init__(self, tmp_path: Path) -> None:
        settings = ec2_settings()
        self.identity = Identity(
            name=f"inst-{uuid.uuid4().hex[:8]}",
            instance_id=_synthetic_instance_id(17),
            account=_synthetic_account_id(),
            region=settings["REMOTE_AWS_REGION"],
            profile=settings["REMOTE_AWS_PROFILE"],
        )
        self.home = tmp_path / "home"
        self.home.mkdir()
        self.scratch = tmp_path / "scratch"
        self.scratch.mkdir()
        self.root = checkout(tmp_path, SHELL_ENV)
        git(self.root, "remote", "add", "origin", ORIGIN_URL)
        directory = self.root / "remote-instances" / self.identity.name
        directory.mkdir(parents=True)
        (directory / "terragrunt.hcl").write_text(INSTANCE_HCL, encoding="utf-8")
        shutil.copy2(_ROOT / _ROOT_HCL, self.root / _ROOT_HCL)
        self.kit = StubKit(tmp_path)
        self.kit.docker.answer(
            "context", "inspect", returncode=1, stderr="context not found\n"
        )
        self.clouds = Clouds(tmp_path)
        self._answer_the_clouds()
        self._pythons: list[StandInPython] = []

    @property
    def certs_dir(self) -> Path:
        """Where the id store and the certificate material of the instance live."""
        return self.home / ".docker" / "certs" / self.identity.name

    @property
    def id_file(self) -> Path:
        return self.certs_dir / "instance-id"

    def record_id(self) -> str:
        """Record the instance id the way the per-instance id store holds it, and return
        it."""
        self.certs_dir.mkdir(parents=True, exist_ok=True)
        self.id_file.write_text(self.identity.instance_id + "\n", encoding="utf-8")
        return self.identity.instance_id

    def settings(
        self, *, region: bool = True, profile: bool = True, instance_id: bool = False
    ) -> Path:
        """A file of `shell.env` lines that name the region and the profile of the case,
        and the instance id when asked, as the file a user keeps beside the checkout
        does."""
        lines = []
        if instance_id:
            lines.append(f"export REMOTE_INSTANCE_ID='{self.identity.instance_id}'\n")
        if region:
            lines.append(f"export REMOTE_AWS_REGION='{self.identity.region}'\n")
        if profile:
            lines.append(f"export REMOTE_AWS_PROFILE='{self.identity.profile}'\n")
        path = self.scratch / f"settings-{uuid.uuid4().hex}"
        path.write_text("".join(lines), encoding="utf-8")
        return path

    def watch(
        self,
        *subcommands: str,
        environment: tuple[str, ...] = (),
        module: str = CLI_MODULE,
    ) -> StandInPython:
        """Answer `subcommands` of `module` (the CLI unless a case names another) with a
        stand-in that records each call and the value of `environment` it ran with.

        Every other call runs for real. A case may watch more than one module: the
        stand-ins stand one behind the other on PATH.
        """
        folder = self.scratch / f"python-{len(self._pythons)}"
        folder.mkdir()
        stand_in = StandInPython(
            folder, subcommands, environment=environment, module=module
        )
        self._pythons.append(stand_in)
        return stand_in

    def watch_forwards(self) -> StandInPython:
        """Answer `forwards open`, which a `connect-start` ends with, with a stand-in
        that records its arguments, so a case reads what the forward was asked to open
        and no tunnel is made."""
        return self.watch("open", module=FORWARDS_MODULE)

    def environment(
        self, *, settings: Path | None = None, env: Mapping[str, str] | None = None
    ) -> dict[str, str]:
        """The environment of a run: the stand-ins first on PATH, a home of the case's
        own, and `env`.

        The region and the profile are in it only when `env` gives them, so a case says
        where its values come from: the environment, or the settings file.
        """
        folders = [str(self.clouds.bin_dir), self.kit.environment()["PATH"]]
        folders[:0] = [str(stand_in.directory) for stand_in in self._pythons]
        unset = self.scratch / f"no-settings-{uuid.uuid4().hex}"
        environment = self.kit.environment(
            HOME=str(self.home),
            TMPDIR=str(self.scratch),
            LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT,
            REPO_SHELL_ENV=str(settings or unset),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            PATH=os.pathsep.join(folders),
            **(env or {}),
        )
        for command in CLOUD_COMMANDS:
            found = shutil.which(command, path=environment["PATH"])
            assert found == str(self.clouds.bin_dir / command), (
                f"`{command}` must be the stand-in and no real one, not {found}"
            )
        return environment

    def make(
        self,
        *arguments: str,
        named: bool = True,
        settings: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """`make <arguments>` over the checkout, run to its end, for this instance
        unless `named` is false."""
        make = shutil.which("make")
        assert make is not None, "make must be installed to run this suite"
        instance = [f"INSTANCE={self.identity.name}"] if named else []
        return self._finish(
            run(
                [make, "--no-print-directory", "-C", str(self.root), *arguments]
                + instance,
                self.environment(settings=settings, env=env),
                cwd=self.root,
            )
        )

    def script(
        self,
        name: str,
        *arguments: str,
        settings: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """`.devcontainer/remote-docker/<name> <arguments>` of the checkout for this
        instance, as a target of make runs it."""
        return self._script(name, arguments, settings, env, resolve_first=False)

    def script_after_resolution(
        self,
        name: str,
        *arguments: str,
        settings: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        """The script of `script`, run as a step of a recipe that has already resolved
        the instance: it inherits the exports of the resolver and its flag that
        resolution is done, as a script a recipe starts does."""
        return self._script(name, arguments, settings, env, resolve_first=True)

    def _script(
        self,
        name: str,
        arguments: tuple[str, ...],
        settings: Path | None,
        env: Mapping[str, str] | None,
        *,
        resolve_first: bool,
    ) -> subprocess.CompletedProcess[str]:
        bash = shutil.which("bash")
        assert bash is not None, "bash must be installed to run this suite"
        remote_docker = self.root / ".devcontainer" / "remote-docker"
        command = [bash, str(remote_docker / name), *arguments]
        if resolve_first:
            resolve = (
                'set -euo pipefail; source "$1"; shift; rd_resolve_instance; exec "$@"'
            )
            command = [
                bash,
                "-c",
                resolve,
                "resolve",
                str(remote_docker / "lib.sh"),
            ] + (command)
        return self._finish(
            run(
                command,
                self.environment(
                    settings=settings,
                    env={"INSTANCE": self.identity.name, **(env or {})},
                ),
                cwd=self.root,
            )
        )

    def _finish(
        self, done: subprocess.CompletedProcess[str]
    ) -> subprocess.CompletedProcess[str]:
        """The result of a run, once no call it made is known to carry a placeholder."""
        self.assert_no_placeholder()
        return done

    def assert_no_placeholder(self) -> None:
        """Fail, naming each call, when a call of `aws` or `terragrunt` was given a
        placeholder."""
        offending = placeholder_calls(self.clouds.timeline())
        assert not offending, "a command was given a placeholder as an argument: " + (
            "; ".join(
                f"{command} {' '.join(call.argv[:2])} was given "
                + ", ".join(
                    argument for argument in call.argv if PLACEHOLDER.search(argument)
                )
                for command, call in offending
            )
        )

    def _answer_the_clouds(self) -> None:
        aws = self.clouds.aws
        aws.answer("sts", "get-caller-identity", stdout=f"{self.identity.account}\n")
        aws.answer("s3api", "head-bucket")
        aws.answer("ec2", "describe-instances", stdout="running\n")
        aws.answer("ssm", "describe-parameters", stdout=json.dumps(_PUBLISHED))
        aws.answer("ec2", "describe-instance-status", stdout="ok\tok\n")
        aws.answer("ssm", "send-command", stdout=json.dumps(_STARTED))
        aws.answer("ssm", "wait", "command-executed")
        aws.answer("ssm", "get-command-invocation", stdout=json.dumps(_INSTALLED))
        aws.answer("ssm", "put-parameter")
        aws.answer("ssm", "delete-parameter")
        terragrunt = self.clouds.terragrunt
        for subcommand in ("init", "validate", "apply"):
            terragrunt.answer(subcommand)
        terragrunt.answer("plan", stdout=PLAN_OUTPUT)
        terragrunt.answer(
            "output", "-raw", "instance_id", stdout=self.identity.instance_id
        )
