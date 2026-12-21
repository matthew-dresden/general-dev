"""Fakes for the profile push suites: a container that runs for real, a Mac that answers.

The push talks to two machines through two injected runners, and these are the doubles for both.

`FakeContainer` is a container in a folder. It runs every command the push hands it as a real
process, with a home folder, a `/etc` and a `PATH` inside the folder, so the scripts the push
writes are the ones that run: a mode, an umask or a glob that a recorder would not notice is
checked by the file system. Only `gh` is a stand-in, since signing in needs GitHub: it takes the
token on stdin, learns whose it is from a table, and keeps `hosts.yml` in the shape `gh` does.
Every call is recorded with its argv, its stdin, its stdout and its exit status.

`FakeMac` answers the four commands that run on the Mac: `git credential fill`, `gh auth token`,
`security find-generic-password` and `aws configure export-credentials`. Each answer is a
sentinel, a value generated for the run, so a test can plant a value and then ask where it
appears. It records argv, stdin and the environment of every call.

`module` imports a module of `devcontainer_config` when a case runs and fails the case, naming the
module, when it does not exist yet, so a suite written before the module is an explicit failure
and never a collection error.

Subprocess timeouts come from `hostprobe.read_positive_seconds`, as every suite does.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Protocol

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.profile import Profile
from profile_support import TEMPLATES, changed, fixture_document, profile_module

_TIMEOUT_ENV_VAR = "PROFILE_PUSH_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

PROJECT = "demo-project"
GITHUB_HOST = "github.com"
EXPIRY = "2099-01-01T00:00:00+00:00"

# One change to the fixture profile: the path to a key, and what it is set to.
Edit = tuple[tuple[str, ...], object]

_GH_STUB = '''#!@PYTHON@
"""A stand-in for gh: sign in with a token on stdin, sign out, keep hosts.yml in gh's shape."""

import json
import os
import sys

os.umask(0o022)
config = os.path.join(os.environ["HOME"], ".config", "gh")
hosts = os.path.join(config, "hosts.yml")
state = os.path.join(config, "stub-state.json")
with open(os.environ["GH_STUB_TOKENS"], encoding="utf-8") as handle:
    owners = json.load(handle)


def load():
    if os.path.exists(state):
        with open(state, encoding="utf-8") as handle:
            return json.load(handle)
    return {"users": {}, "active": None}


def save(data):
    os.makedirs(config, exist_ok=True)
    with open(state, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    if not data["users"]:
        if os.path.exists(hosts):
            os.remove(hosts)
        return
    lines = ["github.com:", "    git_protocol: https", "    users:"]
    for user, token in data["users"].items():
        lines += ["        " + user + ":", "            oauth_token: " + token]
    lines += ["    oauth_token: " + data["users"][data["active"]], "    user: " + data["active"]]
    with open(hosts, "w", encoding="utf-8") as handle:
        handle.write("\\n".join(lines) + "\\n")


args = sys.argv[1:]
if args[:2] == ["auth", "login"]:
    if "--with-token" not in args or "--insecure-storage" not in args:
        sys.exit("gh stub: login needs --with-token and --insecure-storage")
    token = sys.stdin.read().strip()
    user = owners.get(token)
    if user is None:
        print("error validating token", file=sys.stderr)
        sys.exit(1)
    data = load()
    data["users"][user] = token
    data["active"] = user
    save(data)
elif args[:2] == ["auth", "logout"]:
    user = args[args.index("--user") + 1]
    data = load()
    data["users"].pop(user, None)
    data["active"] = next(reversed(list(data["users"])), None)
    save(data)
else:
    sys.exit("gh stub: unsupported command")
'''


class Finding(Protocol):
    @property
    def item(self) -> str: ...

    @property
    def problem(self) -> str: ...


class PushReported(Protocol):
    """The part of `PushReport` the suites read."""

    @property
    def written(self) -> tuple[str, ...]: ...

    @property
    def removed(self) -> tuple[str, ...]: ...

    @property
    def rebuild(self) -> tuple[str, ...]: ...

    def lines(self) -> tuple[str, ...]: ...


class VerifyReported(Protocol):
    """The part of `VerifyReport` the suites read."""

    @property
    def ok(self) -> bool: ...

    @property
    def passed(self) -> tuple[str, ...]: ...

    @property
    def findings(self) -> tuple[Finding, ...]: ...

    def lines(self) -> tuple[str, ...]: ...


def module(name: str) -> ModuleType:
    """`devcontainer_config.<name>`, or an explicit failure naming it when it does not exist."""
    qualified = f"devcontainer_config.{name}"
    try:
        return importlib.import_module(qualified)
    except ModuleNotFoundError as error:
        if error.name != qualified:
            raise
        pytest.fail(f"the module {qualified} does not exist yet")


def sentinel(label: str) -> str:
    """A value generated for this run, which no source file holds."""
    return f"sentinel-{label}-{uuid.uuid4().hex}"


def profile_of(*edits: Edit, name: str = "demo") -> Profile:
    """The fixture profile with each edit made, parsed."""
    parsed: Profile = profile_module().parse_profile(changed(fixture_document(), *edits), name=name)
    return parsed


@dataclass(frozen=True)
class MacCall:
    argv: tuple[str, ...]
    stdin: str | None
    env: Mapping[str, str] | None


class FakeMac:
    """The commands the push runs on the Mac, each answered with a sentinel."""

    def __init__(
        self,
        *,
        git: Mapping[str, str],
        gh: Mapping[str, str],
        keychain: Mapping[str, str],
        aws: Mapping[str, tuple[str, str, str]],
        keychain_for_any_service: str | None = None,
    ) -> None:
        self.git = dict(git)
        self.gh = dict(gh)
        self.keychain = dict(keychain)
        self.aws = dict(aws)
        self.keychain_for_any_service = keychain_for_any_service
        self.calls: list[MacCall] = []

    def __call__(
        self, argv: Sequence[str], stdin: str | None, *, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        self.calls.append(MacCall(command, stdin, env))
        if command[:3] == ("git", "credential", "fill"):
            return self._fill(command, stdin or "")
        if command[:3] == ("gh", "auth", "token"):
            return self._gh_token(command)
        if command[:2] == ("security", "find-generic-password"):
            return self._keychain(command)
        if command[:3] == ("aws", "configure", "export-credentials"):
            return self._aws(command)
        raise AssertionError(f"the Mac was asked something this fake does not answer: {command}")

    def _fill(self, argv: tuple[str, ...], stdin: str) -> subprocess.CompletedProcess[str]:
        asked = dict(line.split("=", 1) for line in stdin.splitlines() if "=" in line)
        user = asked.get("username", "")
        if user not in self.git:
            return subprocess.CompletedProcess(
                argv, 128, "", "fatal: no credential for that user\n"
            )
        answer = (
            f"protocol=https\nhost={asked['host']}\nusername={user}\npassword={self.git[user]}\n"
        )
        return subprocess.CompletedProcess(argv, 0, answer, "")

    def _gh_token(self, argv: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        user = argv[argv.index("--user") + 1] if "--user" in argv else ""
        if user not in self.gh:
            return subprocess.CompletedProcess(argv, 1, "", "no token found\n")
        return subprocess.CompletedProcess(argv, 0, self.gh[user] + "\n", "")

    def _keychain(self, argv: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        service = argv[argv.index("-s") + 1]
        value = self.keychain.get(service, self.keychain_for_any_service)
        if value is None:
            return subprocess.CompletedProcess(argv, 44, "", "could not be found\n")
        return subprocess.CompletedProcess(argv, 0, value + "\n", "")

    def _aws(self, argv: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        profile = argv[argv.index("--profile") + 1]
        if profile not in self.aws:
            return subprocess.CompletedProcess(argv, 255, "", "the profile could not be found\n")
        key, secret, token = self.aws[profile]
        document = {
            "Version": 1,
            "AccessKeyId": key,
            "SecretAccessKey": secret,
            "SessionToken": token,
            "Expiration": EXPIRY,
        }
        return subprocess.CompletedProcess(argv, 0, json.dumps(document) + "\n", "")

    def asked_of_git(self) -> list[str]:
        """The stdin of every `git credential fill`, in order."""
        return [
            call.stdin or ""
            for call in self.calls
            if call.argv[:3] == ("git", "credential", "fill")
        ]

    def argv_text(self) -> str:
        return "\n".join(" ".join(call.argv) for call in self.calls)


@dataclass(frozen=True)
class ContainerCall:
    argv: tuple[str, ...]
    stdin: str | None
    root: bool
    returncode: int
    stdout: str


@dataclass
class FakeContainer:
    """A container in a folder: every command runs for real against a home and an `/etc` in it."""

    root: Path
    gh_tokens: Mapping[str, str] = field(default_factory=dict)
    environment: Mapping[str, str] = field(default_factory=dict)
    umask: str = "022"
    calls: list[ContainerCall] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        (self.root / "bin").mkdir(exist_ok=True)
        stub = self.root / "bin" / "gh"
        stub.write_text(_GH_STUB.replace("@PYTHON@", sys.executable), encoding="utf-8")
        stub.chmod(stat.S_IRWXU)
        (self.root / "gh-tokens.json").write_text(
            json.dumps(dict(self.gh_tokens)), encoding="utf-8"
        )

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def etc(self) -> Path:
        return self.root / "etc"

    def path(self, name: str) -> Path:
        """`name` as a file of the container: absolute names live under `etc`, others in home."""
        return self.root / name.lstrip("/") if name.startswith("/") else self.home / name

    def _environment(self) -> dict[str, str]:
        git = shutil.which("git")
        directories = ["/usr/bin", "/bin"] + ([str(Path(git).parent)] if git else [])
        return {
            "HOME": str(self.home),
            "PATH": os.pathsep.join([str(self.root / "bin"), *directories]),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GH_STUB_TOKENS": str(self.root / "gh-tokens.json"),
            **self.environment,
        }

    def _translate(self, argument: str) -> str:
        return str(self.root / argument.lstrip("/")) if argument.startswith("/etc/") else argument

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        translated = [self._translate(part) for part in command]
        done = subprocess.run(
            ["sh", "-c", f'umask {self.umask}; exec "$0" "$@"', *translated],
            input="" if stdin is None else stdin,
            capture_output=True,
            text=True,
            env=self._environment(),
            cwd=self.root,
            check=False,
            timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        )
        self.calls.append(ContainerCall(command, stdin, root, done.returncode, done.stdout))
        return done

    def mode(self, name: str) -> int:
        return stat.S_IMODE(self.path(name).stat().st_mode)

    def read(self, name: str) -> str:
        return self.path(name).read_text(encoding="utf-8")

    def write(self, name: str, text: str, mode: int = 0o600) -> None:
        target = self.path(name)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        target.chmod(mode)

    def stdin_holding(self, needle: str) -> list[ContainerCall]:
        """Every call whose stdin holds `needle`."""
        return [call for call in self.calls if needle in (call.stdin or "")]

    def argv_text(self) -> str:
        return "\n".join(" ".join(call.argv) for call in self.calls)

    def output_text(self) -> str:
        return "\n".join(call.stdout for call in self.calls)


def a_mac(
    *, keychain_project: str = PROJECT, with_any_service: str | None = None
) -> tuple[FakeMac, Mapping[str, str]]:
    """A Mac that answers for the fixture profile, and the sentinels it answers with."""
    values = {
        "git-personal-user": sentinel("git-personal"),
        "git-work-user": sentinel("git-work"),
        "gh-personal-user": sentinel("gh-personal"),
        "gh-work-user": sentinel("gh-work"),
        "keychain-token": sentinel("keychain-token"),
        "keychain-zai": sentinel("keychain-zai"),
        "aws-key": sentinel("aws-key"),
        "aws-secret": sentinel("aws-secret"),
        "aws-session": sentinel("aws-session"),
    }
    mac = FakeMac(
        git={"personal-user": values["git-personal-user"], "work-user": values["git-work-user"]},
        gh={"personal-user": values["gh-personal-user"], "work-user": values["gh-work-user"]},
        keychain={
            f"devcontainer/{keychain_project}/EXAMPLE_API_TOKEN": values["keychain-token"],
            "example-service": values["keychain-zai"],
        },
        aws={"example-dev": (values["aws-key"], values["aws-secret"], values["aws-session"])},
        keychain_for_any_service=with_any_service,
    )
    return mac, values


def a_container(
    root: Path,
    values: Mapping[str, str],
    *,
    environment: Mapping[str, str] | None = None,
    umask: str = "022",
) -> FakeContainer:
    """A container that knows the tokens `a_mac` answers with, and runs under `umask`."""
    tokens = {
        values["gh-personal-user"]: "personal-user",
        values["gh-work-user"]: "work-user",
    }
    toggles = (
        {"ZAI_ENABLED": "1", "OPENROUTER_ENABLED": "0"} if environment is None else environment
    )
    return FakeContainer(root, gh_tokens=tokens, environment=toggles, umask=umask)


def push_profile(
    profile: Profile,
    container: FakeContainer,
    mac: FakeMac,
    *,
    templates_dir: Path = TEMPLATES,
) -> PushReported:
    """The push of `profile` into `container`, with the Mac answering."""
    report: PushReported = module("profile_push").push(
        profile,
        templates_dir=templates_dir,
        keychain_project=PROJECT,
        container=container,
        mac=mac,
    )
    return report


def verify_profile(
    profile: Profile, container: FakeContainer, *, templates_dir: Path = TEMPLATES
) -> VerifyReported:
    """What `verify` finds in `container` for `profile`."""
    report: VerifyReported = module("profile_verify").verify(
        profile, templates_dir=templates_dir, container=container
    )
    return report


def nothing_observed() -> object:
    """The state of a container that holds nothing."""
    return profile_module().State(
        secrets=frozenset(),
        aws_export=frozenset(),
        gh_accounts=frozenset(),
        git_accounts=frozenset(),
        identity={},
        provider=None,
        opencode={},
        files=frozenset(),
    )
