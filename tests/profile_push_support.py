"""Fakes for the profile push suites: a container that runs for real, a Mac that
answers.

The push talks to two machines through two injected runners, and these are the doubles
for both.

`FakeContainer` is a container in a folder. It runs every command the push hands it as a
real process, with a home folder, a `/etc` and a `PATH` inside the folder, so the
scripts the push writes are the ones that run: a mode, an umask or a glob that a
recorder would not notice is checked by the file system. Only `gh` is a stand-in, since
signing in needs GitHub: it takes the token on stdin, learns whose it is from a table,
and keeps `hosts.yml` in the shape `gh` does, which is also the only state it has, so
an account written into that file by hand is one it knows. It signs out as `gh auth
logout` does: unless `--no-revoke` is given the token is revoked on GitHub, which
`FakeGitHub` records and `FakeMac.token_is_valid` reads, and either way the host's saved
credentials leave `~/.git-credentials`. A sign-out of an account that is not signed in
fails and changes nothing, which is `gh`'s behavior as recalled: nothing here can run
`gh auth` to confirm it, so a case may rely on the refusal and not on its wording. Every
call is recorded with its argv, its stdin, its stdout and its exit status. `standing_in`
puts a stand-in for one more command ahead of the real one for the length of a block,
for a case that needs a tool of the container to fail. `TokenCheckAnswering` wraps a
container and answers the token check of `verify` with a status the case chooses, for a
case that needs an end no tool of the container can be made to give.

The commands of the bundles are stand-ins too, and they are kept apart on purpose.
`login_commands` are installed where a login shell finds them: the folder `login-bin`,
which is the whole PATH of the stand-in login shell (`getent passwd` names it as the
container user's shell, as it does in a real container). `exec_commands` are installed
where a plain `docker exec` finds them and a login shell does not, which is where the
global npm tools sit when the node feature's PATH is not set for an exec. The PATH of
the stand-in login shell is `login-bin` alone, so a bundle's command is absent to the
probe unless a case installs it, whatever the machine running the suite carries.

An interactive login, `-lic`, which is how a person's terminal and the environment probe
of VS Code start the shell, is handed to the real `bash` or `zsh` that `login_shell`
names, over the startup files in the container's home folder. `install_startup` writes
those files as postCreate leaves them, the startup block of `hostcreds` included, so a
case that reads a variable there reads what the real block exports under a real shell.

`FakeMac` answers the four commands that run on the Mac: `git credential fill`, `gh auth
token`, `security find-generic-password` and `aws configure export-credentials`. Each
answer is a sentinel, a value generated for the run, so a test can plant a value and
then ask where it appears. It records argv, stdin and the environment of every call.
`said_in` is that question: whether a text says a planted value as it is, reversed,
encoded or in pieces.

`module` imports a module of `devcontainer_config` when a case runs and fails the case,
naming the module, when it does not exist yet, so a suite written before the module is
an explicit failure and never a collection error.

Subprocess timeouts come from `hostprobe.read_positive_seconds`, as every suite does.
"""

from __future__ import annotations

import base64
import importlib
import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Protocol

import pytest
from devcontainer_config import hostcreds
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.profile_state import ContainerRunner
from devcontainer_config.repo import find_root
from gd_kit.profile import Profile
from gd_kit.profile.bundles import (
    BUNDLE_COMMANDS,
    BUNDLES_ENV,
    DEFAULT_BUNDLES,
    TOOL_REF_ENV,
)
from profile_support import TEMPLATES, changed, fixture_document, profile_module
from token_samples_support import a_github_token

_TIMEOUT_ENV_VAR = "PROFILE_PUSH_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

PROJECT = "demo-project"
# The templates the repository ships, one for each provider a profile may name.
SHIPPED_TEMPLATES = (
    find_root(Path(__file__).resolve().parent) / ".devcontainer" / "claude-providers"
)
GITHUB_HOST = "github.com"
GH_HOSTS = ".config/gh/hosts.yml"
EXPIRY = "2099-01-01T00:00:00+00:00"

# One change to the fixture profile: the path to a key, and what it is set to.
Edit = tuple[tuple[str, ...], object]

# Python removes a trailing backslash and its newline inside this string, so the script
# text has no line break where a line below ends in a backslash.
_GH_STUB = '''#!@PYTHON@
"""A stand-in for gh: sign in with a token on stdin, sign out, keep hosts.yml in \
gh's shape.

A sign-out has the two effects of `gh auth logout` that a push has to live with. \
Unless it is given
`--no-revoke` it revokes the token of the account on GitHub, which is the file \
GH_STUB_GITHUB names:
a token the host handed to the container is the host's own token, so the host's \
stand-in reads the
same file. Every sign-out, with the flag or without it, also removes the host's \
saved credentials
from git's store, `~/.git-credentials`, as `git credential reject` does for \
the whole host. A flag
named in GH_STUB_UNKNOWN_FLAGS is one this gh does not have, and gh \
answers it as cobra does.
"""

import json
import os
import sys
from urllib.parse import urlsplit

os.umask(0o022)
home = os.environ["HOME"]
config = os.path.join(home, ".config", "gh")
hosts = os.path.join(config, "hosts.yml")
credentials = os.path.join(home, ".git-credentials")
github = os.environ["GH_STUB_GITHUB"]
with open(os.environ["GH_STUB_TOKENS"], encoding="utf-8") as handle:
    owners = json.load(handle)


def revoked():
    with open(github, encoding="utf-8") as handle:
        return json.load(handle)


def revoke(token):
    tokens = revoked()
    if token not in tokens:
        tokens.append(token)
    with open(github, "w", encoding="utf-8") as handle:
        json.dump(tokens, handle)


def forget_credentials(host):
    if not os.path.exists(credentials):
        return
    with open(credentials, encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    with open(credentials, "w", encoding="utf-8") as handle:
        handle.write("".join(line + "\\n" for line in lines \
if urlsplit(line).hostname != host))


def load():
    """The accounts of github.com in hosts.yml, which is where gh keeps them, so an
    account written into the file by hand is one gh knows."""
    data = {"users": {}, "active": None}
    if not os.path.exists(hosts):
        return data
    with open(hosts, encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    in_host = in_users = False
    account = None
    for line in lines:
        text = line.strip()
        depth = len(line) - len(line.lstrip())
        if not text or text.startswith("#"):
            continue
        if depth == 0:
            in_host, in_users = text == "github.com:", False
        elif in_host and depth == 4:
            in_users = text == "users:"
            if text.startswith("user:"):
                data["active"] = text.split(":", 1)[1].strip()
        elif in_host and in_users and depth == 8:
            account = text.rstrip(":")
            data["users"][account] = None
        elif in_host and in_users and depth == 12 and text.startswith("oauth_token:"):
            data["users"][account] = text.split(":", 1)[1].strip()
    return data


def save(data):
    os.makedirs(config, exist_ok=True)
    if not data["users"]:
        if os.path.exists(hosts):
            os.remove(hosts)
        return
    lines = ["github.com:", "    git_protocol: https", "    users:"]
    for user, token in data["users"].items():
        lines += ["        " + user + ":", "            oauth_token: " + token]
    lines += ["    oauth_token: " + data["users"][data["active"]], \
"    user: " + data["active"]]
    with open(hosts, "w", encoding="utf-8") as handle:
        handle.write("\\n".join(lines) + "\\n")


args = sys.argv[1:]
for unknown in filter(None, os.environ.get("GH_STUB_UNKNOWN_FLAGS", "").split(",")):
    if unknown in args:
        sys.exit("unknown flag: " + unknown + "\\n\\nUsage:  gh " + \
" ".join(args[:2]) + " [flags]")
if args[:2] == ["auth", "login"]:
    if "--with-token" not in args or "--insecure-storage" not in args:
        sys.exit("gh stub: login needs --with-token and --insecure-storage")
    token = sys.stdin.read().strip()
    user = owners.get(token)
    if user is None:
        print("error validating token", file=sys.stderr)
        sys.exit(1)
    if token in revoked():
        print("error validating token: HTTP 401: Bad credentials", file=sys.stderr)
        sys.exit(1)
    data = load()
    data["users"][user] = token
    data["active"] = user
    save(data)
elif args[:2] == ["auth", "logout"]:
    user = args[args.index("--user") + 1]
    data = load()
    if user not in data["users"]:
        sys.exit("not logged in to " + args[args.index("--hostname") + 1] + \
" account " + user)
    token = data["users"].pop(user)
    if token is not None and "--no-revoke" not in args:
        revoke(token)
    data["active"] = next(reversed(list(data["users"])), None)
    save(data)
    forget_credentials(args[args.index("--hostname") + 1])
else:
    sys.exit("gh stub: unsupported command")
'''

# `getent passwd <user>` as the container answers it: the user's line, whose last field
# is the login shell, here the stand-in below.
_GETENT_STUB = """#!/bin/sh
[ "$1" = passwd ] || exit 2
printf '%s:x:1000:1000::/home/%s:@SHELL@\\n' "$2" "$2"
"""

# A login shell: given `-lc` and a script, as every shell is, it runs the script with
# the PATH a login sets up, which here is the folder of the commands installed for a
# login shell. A login prints what the profile scripts print (a message of the day, a
# notice), which LOGIN_BANNER is. Given `-lic`, which is what a person's terminal and
# the environment probe of VS Code start, it is the real shell
# `FakeContainer.login_shell` names, run with the home folder's own startup files, so
# what a case plants there is what the shell reads.
_LOGIN_SHELL_STUB = """#!/bin/sh
case "$1" in
-lc) ;;
-lic)
  [ -n @REAL_SHELL@ ] || { echo "login shell stand-in: no real shell" >&2; exit 2; }
  exec @REAL_SHELL@ "$@" ;;
*) echo "login shell stand-in: expected -lc or -lic" >&2; exit 2 ;;
esac
script=$2
shift 2
[ -z "$LOGIN_BANNER" ] || printf '%s\\n' "$LOGIN_BANNER"
PATH=@LOGIN_BIN@
export PATH
exec /bin/sh -c "$script" "$@"
"""

_COMMAND_STUB = "#!/bin/sh\nexit 0\n"


class Finding(Protocol):
    @property
    def item(self) -> str: ...

    @property
    def problem(self) -> str: ...

    @property
    def rebuild(self) -> bool: ...


class PushReported(Protocol):
    """The part of `PushReport` the suites read."""

    @property
    def written(self) -> tuple[str, ...]: ...

    @property
    def removed(self) -> tuple[str, ...]: ...

    @property
    def rebuild(self) -> Sequence[object]: ...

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

    def remedy_lines(self, profile_name: str) -> tuple[str, ...]: ...


def module(name: str) -> ModuleType:
    """`devcontainer_config.<name>`, or an explicit failure naming it when it does not
    exist."""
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


# The shortest part of a value's random tail that counts as the value being said. A
# shorter one would match ordinary text.
_WINDOW = 12

# The first characters of a base64 text that depend on the bytes before the value, for a
# value that starts after 0, 1 and 2 bytes of a longer text. The last group, which may
# hold bytes after the value, is left out too.
_BASE64_LEADING = (0, 2, 3)
_BASE64_TRAILING = 4


def _forms(value: str) -> set[str]:
    """Every way a command may say `value`, in lower case: as it is, reversed,
    percent-encoded, as hex, as base64 whatever the place of the value in a longer text,
    and every window of its random tail and of that tail reversed, which is what a
    prefix, a suffix or a piece of it leaves.

    Raises:
        ValueError: `value` is shorter than a window, so it could not be told from
            ordinary text.
    """
    if len(value) < _WINDOW:
        raise ValueError(
            f"a value of {len(value)} characters is too short to tell from text"
        )
    raw = value.encode()
    forms = {value, value[::-1], raw.hex(), "".join(f"%{byte:02x}" for byte in raw)}
    for padding, leading in enumerate(_BASE64_LEADING):
        encoded = base64.b64encode(bytes(padding) + raw).decode()
        forms.add(encoded[leading:-_BASE64_TRAILING])
    tail = value.rsplit("-", 1)[-1]
    for part in (tail, tail[::-1]):
        forms |= {
            part[start : start + _WINDOW] for start in range(len(part) - _WINDOW + 1)
        }
    return {form.lower() for form in forms}


def said_in(values: Mapping[str, str], text: str) -> list[str]:
    """The names of the planted values that `text` says, in any form `_forms` lists.

    The comparison ignores case and also reads `text` with its white space removed, so a
    value that a command split over lines, or a base64 text that wraps, is still seen.
    A check for the value as it is cannot see a command that prints it reversed or
    encoded, which is what a leak through a script would most likely look like.

    Raises:
        ValueError: a value is too short to tell from ordinary text.
    """
    heard = text.lower()
    joined = "".join(heard.split())
    return [
        name
        for name, value in values.items()
        if any(form in heard or form in joined for form in _forms(value))
    ]


def profile_of(*edits: Edit, name: str = "demo") -> Profile:
    """The fixture profile with each edit made, parsed."""
    parsed: Profile = profile_module().parse_profile(
        changed(fixture_document(), *edits), name=name
    )
    return parsed


def a_profile_using(provider: str) -> Profile:
    """A valid profile whose Claude provider is `provider`, with the secret it needs.

    A provider that reads a key gets that secret from the keychain and the fixture's
    other secrets are dropped, and `bedrock` gets the AWS profile the fixture exports.
    """
    needed = profile_module("model").PROVIDER_SECRETS.get(provider)
    claude: dict[str, object] = {"provider": provider}
    if provider == "bedrock":
        claude["bedrock"] = {"aws_profile": "example-dev", "region": "us-east-1"}
    return profile_of(
        (("claude",), claude),
        (("secrets",), {} if needed is None else {needed: {"source": "keychain"}}),
    )


class FakeGitHub:
    """What github.com says about a token: valid until a sign-out revokes it.

    The state is one file of the revoked tokens. The `gh` stand-in in the container
    writes it, and `FakeMac.token_is_valid` reads it, so a token the Mac handed to the
    container is the Mac's own, and a revocation in the container is seen on the Mac.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        path.write_text("[]", encoding="utf-8")

    def revoked(self) -> frozenset[str]:
        """Every token a sign-out revoked."""
        return frozenset(json.loads(self.path.read_text(encoding="utf-8")))

    def is_valid(self, token: str) -> bool:
        return token not in self.revoked()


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
        self,
        argv: Sequence[str],
        stdin: str | None,
        *,
        env: Mapping[str, str] | None = None,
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
        raise AssertionError(
            f"the Mac was asked something this fake does not answer: {command}"
        )

    def _fill(
        self, argv: tuple[str, ...], stdin: str
    ) -> subprocess.CompletedProcess[str]:
        asked = dict(line.split("=", 1) for line in stdin.splitlines() if "=" in line)
        user = asked.get("username", "")
        if user not in self.git:
            return subprocess.CompletedProcess(
                argv, 128, "", "fatal: no credential for that user\n"
            )
        answer = (
            f"protocol=https\nhost={asked['host']}\nusername={user}\n"
            f"password={self.git[user]}\n"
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
            return subprocess.CompletedProcess(
                argv, 255, "", "the profile could not be found\n"
            )
        key, secret, token = self.aws[profile]
        document = {
            "Version": 1,
            "AccessKeyId": key,
            "SecretAccessKey": secret,
            "SessionToken": token,
            "Expiration": EXPIRY,
        }
        # The document as `aws configure export-credentials` prints it: indented, on
        # several lines, which is the shape a fragment is rendered from in a container.
        return subprocess.CompletedProcess(
            argv, 0, json.dumps(document, indent=2) + "\n", ""
        )

    def token_is_valid(self, user: str, github: FakeGitHub) -> bool:
        """True when the token this Mac holds for `user` is still valid on `github`."""
        return github.is_valid(self.gh[user])

    def asked_of_git(self) -> list[str]:
        """The stdin of every `git credential fill`, in order."""
        return [
            call.stdin or ""
            for call in self.calls
            if call.argv[:3] == ("git", "credential", "fill")
        ]

    def argv_text(self) -> str:
        return "\n".join(" ".join(call.argv) for call in self.calls)


def bash_major_version(path: str) -> int:
    """The major version of the bash at `path`, as that bash says it itself.

    Raises:
        AssertionError: the bash says something that is not a number.
    """
    said = subprocess.run(
        [path, "-c", 'printf "%s" "${BASH_VERSINFO[0]}"'],
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    ).stdout.strip()
    assert said.isdigit(), f"the bash at {path} did not say its version: {said!r}"
    return int(said)


def bash_before_4() -> str | None:
    """The path of the bash 3.2 that macOS ships, `/bin/bash`, when this machine has a
    bash older than 4 there, and None otherwise, as on a machine where it is bash 5."""
    shipped = Path("/bin/bash")
    if shipped.is_file() and bash_major_version(str(shipped)) < 4:
        return str(shipped)
    return None


@dataclass(frozen=True)
class ContainerCall:
    argv: tuple[str, ...]
    stdin: str | None
    root: bool
    returncode: int
    stdout: str
    stderr: str = ""


@dataclass
class FakeContainer:
    """A container in a folder: every command runs for real against a home and an `/etc`
    in it.

    `login_shell` names a real shell, `bash` or `zsh`, that the stand-in login shell
    hands a `-lic` to, so a case that installs the startup files of the container user
    (`install_startup`) runs the shell that reads them. Without it a `-lic` fails.
    """

    root: Path
    gh_tokens: Mapping[str, str] = field(default_factory=dict)
    environment: Mapping[str, str] = field(default_factory=dict)
    umask: str = "022"
    gh_unknown_flags: tuple[str, ...] = ()
    login_commands: Sequence[str] = ()
    exec_commands: Sequence[str] = ()
    login_banner: str = ""
    login_shell: str | None = None
    calls: list[ContainerCall] = field(default_factory=list)
    github: FakeGitHub = field(init=False)

    def __post_init__(self) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        self.github = FakeGitHub(self.root / "github-revoked.json")
        (self.root / "bin").mkdir(exist_ok=True)
        self.stand_ins.mkdir(exist_ok=True)
        stub = self.root / "bin" / "gh"
        stub.write_text(_GH_STUB.replace("@PYTHON@", sys.executable), encoding="utf-8")
        stub.chmod(stat.S_IRWXU)
        (self.root / "gh-tokens.json").write_text(
            json.dumps(dict(self.gh_tokens)), encoding="utf-8"
        )
        self.login_bin.mkdir(exist_ok=True)
        login_shell = self.root / "bin" / "login-shell"
        self._install("getent", _GETENT_STUB.replace("@SHELL@", str(login_shell)))
        self._install(
            login_shell.name,
            _LOGIN_SHELL_STUB.replace("@LOGIN_BIN@", str(self.login_bin)).replace(
                "@REAL_SHELL@", shlex.quote(self._real_shell())
            ),
        )
        for name in self.exec_commands:
            self._install(name, _COMMAND_STUB)
        for name in self.login_commands:
            self._install(name, _COMMAND_STUB, folder=self.login_bin)

    def _real_shell(self) -> str:
        """The path of the real shell `login_shell` names, and the empty text for none.

        A shell that is not on this machine is a failure of the case and not a skipped
        one, as `make test` checks zsh before it runs. So is a bash older than 4: the
        key check's answer travels on a descriptor that bash 3.2, the one macOS ships,
        closes under `-lic`.
        """
        if self.login_shell is None:
            return ""
        found = shutil.which(self.login_shell)
        assert found is not None, f"{self.login_shell!r} is not on PATH"
        if self.login_shell == "bash":
            major = bash_major_version(found)
            assert major >= 4, (
                f"the bash found is {found}, version {major}, and the login shell "
                "cases need bash 4 or newer: put a newer bash first on PATH"
            )
        return found

    def _install(self, name: str, text: str, *, folder: Path | None = None) -> None:
        """An executable `name` holding `text`, in `folder` or else in the exec PATH's
        `bin`."""
        target = (self.root / "bin" if folder is None else folder) / name
        target.write_text(text, encoding="utf-8")
        target.chmod(stat.S_IRWXU)

    @property
    def login_bin(self) -> Path:
        return self.root / "login-bin"

    @property
    def stand_ins(self) -> Path:
        """The folder first on the PATH of a plain exec, empty unless a case is inside
        `standing_in`."""
        return self.root / "stand-ins"

    @contextmanager
    def standing_in(self, name: str, text: str) -> Iterator[None]:
        """Inside the block the command `name` is the script `text`, ahead of the real
        one, and it is gone again after it."""
        target = self.stand_ins / name
        target.write_text(text, encoding="utf-8")
        target.chmod(stat.S_IRWXU)
        try:
            yield
        finally:
            target.unlink()

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def etc(self) -> Path:
        return self.root / "etc"

    def path(self, name: str) -> Path:
        """`name` as a file of the container: absolute names live under `etc`, others in
        home."""
        return (
            self.root / name.lstrip("/") if name.startswith("/") else self.home / name
        )

    def _environment(self) -> dict[str, str]:
        git = shutil.which("git")
        directories = ["/usr/bin", "/bin"] + ([str(Path(git).parent)] if git else [])
        return {
            "HOME": str(self.home),
            "PATH": os.pathsep.join(
                [str(self.stand_ins), str(self.root / "bin"), *directories]
            ),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GH_STUB_TOKENS": str(self.root / "gh-tokens.json"),
            "GH_STUB_GITHUB": str(self.github.path),
            "GH_STUB_UNKNOWN_FLAGS": ",".join(self.gh_unknown_flags),
            "LOGIN_BANNER": self.login_banner,
            **self.environment,
        }

    def _translate(self, argument: str) -> str:
        """`argument` as a path of this container: the absolute folders the container
        has, `/etc` and the workspaces root, live under `root`, the way `/etc` always
        has, so a case seeds what a build leaves in them and a script the push runs
        finds it."""
        if argument.startswith(("/etc/", "/workspaces/")):
            return str(self.root / argument.lstrip("/"))
        return argument

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        translated = [self._translate(part) for part in command]
        environment = self._environment()
        # sh is looked up on the container's own PATH (the one the child runs under),
        # the way the child's exec would, so a stand-in first on it is the sh that
        # runs; nothing found is a failure, not a fall-back.
        sh = shutil.which("sh", path=environment["PATH"])
        if sh is None:
            raise FileNotFoundError(f"sh was not found on {environment['PATH']}")
        # The text is the command's standard input as a file, not through a pipe this
        # process writes, for the reason `tests/test_profile_build.py::_seeded_clone`
        # gives.
        with tempfile.TemporaryFile() as given:
            given.write(("" if stdin is None else stdin).encode("utf-8"))
            given.seek(0)
            done = subprocess.run(
                [sh, "-c", f'umask {self.umask}; exec "$0" "$@"', *translated],
                stdin=given,
                capture_output=True,
                text=True,
                env=environment,
                cwd=self.root,
                check=False,
                timeout=read_positive_seconds(
                    _TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS
                ),
            )
        self.calls.append(
            ContainerCall(
                command, stdin, root, done.returncode, done.stdout, done.stderr
            )
        )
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

    def error_text(self) -> str:
        return "\n".join(call.stderr for call in self.calls)


def with_gh_account(container: FakeContainer, name: str) -> str:
    """The container's `hosts.yml` signed in as one more account, named `name`, and the
    token of that account.

    The account is written into the file and not signed in by `gh`, as a person who
    edits the file or another tool would leave it, so `gh` has no record of it.
    """
    token = sentinel("gh-account-token")
    block = f"    users:\n        {name}:\n            oauth_token: {token}\n"
    container.write(
        GH_HOSTS, container.read(GH_HOSTS).replace("    users:\n", block, 1)
    )
    return token


def a_mac(
    *,
    keychain_project: str = PROJECT,
    with_any_service: str | None = None,
    accounts: Sequence[str] = (),
    github_prefix: str | None = None,
) -> tuple[FakeMac, Mapping[str, str]]:
    """A Mac that answers for the fixture profile, and the sentinels it answers with.

    `accounts` names GitHub accounts beyond the fixture's two, each answered for by git
    and by `gh` under the keys `git-<account>` and `gh-<account>`. The answers of git
    and of `gh` are sentinels, or tokens of the kind `github_prefix` names when that is
    given, which is what a push copies into a container.
    """

    def account_value(label: str) -> str:
        return (
            sentinel(label) if github_prefix is None else a_github_token(github_prefix)
        )

    values = {
        "git-personal-user": account_value("git-personal"),
        "git-work-user": account_value("git-work"),
        "gh-personal-user": account_value("gh-personal"),
        "gh-work-user": account_value("gh-work"),
        "keychain-token": sentinel("keychain-token"),
        "keychain-zai": sentinel("keychain-zai"),
        "aws-key": sentinel("aws-key"),
        "aws-secret": sentinel("aws-secret"),
        "aws-session": sentinel("aws-session"),
    }
    for account in accounts:
        values[f"git-{account}"] = account_value(f"git-{account}")
        values[f"gh-{account}"] = account_value(f"gh-{account}")
    users = ["personal-user", "work-user", *accounts]
    mac = FakeMac(
        git={user: values[f"git-{user}"] for user in users},
        gh={user: values[f"gh-{user}"] for user in users},
        keychain={
            f"devcontainer/{keychain_project}/EXAMPLE_API_TOKEN": values[
                "keychain-token"
            ],
            "example-service": values["keychain-zai"],
        },
        aws={
            "example-dev": (
                values["aws-key"],
                values["aws-secret"],
                values["aws-session"],
            )
        },
        keychain_for_any_service=with_any_service,
    )
    return mac, values


def recorded(
    bundles: Sequence[str] = DEFAULT_BUNDLES, tool_ref: str = ""
) -> dict[str, str]:
    """The two variables a build records in the container's environment, as the override
    writes them: the canonical comma list of the bundles, present and empty for none,
    and the profile's ref text, empty when it has none."""
    return {BUNDLES_ENV: ",".join(bundles), TOOL_REF_ENV: tool_ref}


def commands_of(bundles: Sequence[str]) -> tuple[str, ...]:
    """The commands the bundles put on the path, in the order `BUNDLE_COMMANDS` lists
    them."""
    return tuple(command for name in bundles for command in BUNDLE_COMMANDS[name])


def a_container(
    root: Path,
    values: Mapping[str, str],
    *,
    environment: Mapping[str, str] | None = None,
    umask: str = "022",
    bundles: Sequence[str] | None = DEFAULT_BUNDLES,
    tool_ref: str = "",
    installed: Sequence[str] | None = None,
    holding: Sequence[str] | None = None,
    exec_only: Sequence[str] = (),
    login_banner: str = "",
    login_shell: str | None = None,
) -> FakeContainer:
    """A container that knows the tokens `a_mac` answers with, and runs under `umask`.

    It is built with `bundles` and `tool_ref`, which it records in its environment
    beside whatever `environment` adds (and `environment` never replaces the record),
    and the commands of the bundles named in `installed` are on its login shell's PATH.
    `installed` is `bundles` unless a case says otherwise, so the container holds what
    it recorded. `bundles=None` is a container built before the record existed: it
    records nothing, and `installed` has to say what it holds. `holding` names the
    commands on the login shell's PATH one by one in place of those of `installed`, for
    a container whose contents are not a set of bundles, such as one with a stray
    command. The commands of the bundles in `exec_only` are on the PATH of a plain exec
    and not on the login shell's, and a login that prints `login_banner` before it runs
    what it was given. `login_shell` is the real shell a `-lic` runs under.
    """
    prefix = "gh-"
    tokens = {
        value: key.removeprefix(prefix)
        for key, value in values.items()
        if key.startswith(prefix)
    }
    record = {} if bundles is None else recorded(bundles, tool_ref)
    held = (bundles or ()) if installed is None else installed
    return FakeContainer(
        root,
        gh_tokens=tokens,
        environment={**(environment or {}), **record},
        umask=umask,
        login_commands=commands_of(held) if holding is None else tuple(holding),
        exec_commands=commands_of(exec_only),
        login_banner=login_banner,
        login_shell=login_shell,
    )


# What a stock Ubuntu account starts with, which the container user is made from: the
# profile of a login shell reads `.bashrc` for bash, and a `.bashrc` stops at its first
# lines for a shell that is not interactive. These two texts stand in for the image's
# own files, which no case here reads; what a case relies on is that the startup block
# is appended after the guard, as `.devcontainer.postcreate.sh` appends it.
_PROFILE_TEXT = """if [ -n "$BASH_VERSION" ]; then
    if [ -f "$HOME/.bashrc" ]; then
        . "$HOME/.bashrc"
    fi
fi
"""
_BASHRC_TEXT = """case $- in
    *i*) ;;
      *) return;;
esac
"""


def install_startup(
    container: FakeContainer,
    *,
    block: bool = True,
    noise: Sequence[str] = (),
    after: Sequence[str] = (),
) -> None:
    """The startup files of the container user as postCreate leaves them, for the shell
    `container.login_shell` names.

    `~/.bashrc` for bash, read through `~/.profile`, and `~/.zshenv` for zsh, each
    ending with the startup block `hostcreds.render_startup_block` renders, which is
    what the script appends to each. `block=False` leaves it out, as a container whose
    postCreate never ran. Each line of `noise` is printed by the first file the login
    shell reads, as a message of the day or a profile script does. Each line of `after`
    is shell as it is written, run after the block, so a variable in it expands to what
    the block exported, as in a startup script that echoes its environment.

    Raises:
        ValueError: the container has no real login shell, or one that is neither.
    """
    text = (hostcreds.render_startup_block() if block else "") + "".join(
        f"{line}\n" for line in after
    )
    printed = "".join(f"echo {shlex.quote(line)}\n" for line in noise)
    if container.login_shell == "bash":
        container.write(".profile", printed + _PROFILE_TEXT, 0o644)
        container.write(".bashrc", _BASHRC_TEXT + text, 0o644)
    elif container.login_shell == "zsh":
        container.write(".zshenv", printed + text, 0o644)
    else:
        raise ValueError(f"no startup files for the shell {container.login_shell}")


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


class CheckAnswering:
    """A container that answers the check whose script goes by the name `script` with
    the status and the output a case gives, and every other command as `inner` does.

    It is for a check that ends in a way no tool of the container can be made to end
    in, such as with the status a missing tool leaves. The script's name is `$0` of its
    `sh -c`, the fourth word of the command.
    """

    def __init__(
        self, inner: ContainerRunner, script: str, returncode: int, stdout: str
    ) -> None:
        self.inner = inner
        self.script = script
        self.returncode = returncode
        self.stdout = stdout

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        command = tuple(argv)
        if command[3:4] == (self.script,):
            return subprocess.CompletedProcess(
                command, self.returncode, self.stdout, ""
            )
        return self.inner(argv, stdin, root=root)


class TokenCheckAnswering(CheckAnswering):
    """`CheckAnswering` for the token check of `verify`."""

    def __init__(self, inner: ContainerRunner, returncode: int, stdout: str) -> None:
        super().__init__(
            inner, module("profile_tokens").SCRIPT_NAME, returncode, stdout
        )


class ToolStandingIn:
    """A container that runs the check whose script goes by the name `script` with the
    command `tool` replaced by the script `text`, and every other command, another
    check's use of the same tool included, as `inner` does."""

    def __init__(self, inner: FakeContainer, script: str, tool: str, text: str) -> None:
        self.inner = inner
        self.script = script
        self.tool = tool
        self.text = text

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        if tuple(argv)[3:4] == (self.script,):
            with self.inner.standing_in(self.tool, self.text):
                return self.inner(argv, stdin, root=root)
        return self.inner(argv, stdin, root=root)


class ToolsOnPath:
    """A container that runs the check whose script goes by the name `script` with the
    PATH `folder`, and every other command as `inner` does."""

    def __init__(self, inner: FakeContainer, script: str, folder: Path) -> None:
        self.inner = inner
        self.script = script
        self.folder = folder

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        if tuple(argv)[3:4] != (self.script,):
            return self.inner(argv, stdin, root=root)
        kept = self.inner.environment
        self.inner.environment = {**kept, "PATH": str(self.folder)}
        try:
            return self.inner(argv, stdin, root=root)
        finally:
            self.inner.environment = kept


def a_failing_tool(status: int) -> str:
    """A tool that complains and ends with `status`, as one does that cannot run its
    program or read its input."""
    return f"#!/bin/sh\necho 'the tool failed' >&2\nexit {status}\n"


def verify_profile(
    profile: Profile, container: ContainerRunner, *, templates_dir: Path = TEMPLATES
) -> VerifyReported:
    """What `verify` finds in `container` for `profile`, which is a `FakeContainer` or
    a runner that stands in for one."""
    report: VerifyReported = module("profile_verify").verify(
        profile, templates_dir=templates_dir, container=container
    )
    return report


def nothing_observed() -> object:
    """The state of a container that holds nothing a push writes.

    It was built with the bundles the fixture profile selects and no ref, as
    `a_container` builds one: a build records those and a push neither adds nor removes
    them, so a plan against this state has nothing to report as needing a rebuild.
    """
    return profile_module().State(
        secrets=frozenset(),
        aws_export=frozenset(),
        gh_accounts=frozenset(),
        git_accounts=frozenset(),
        identity={},
        provider=None,
        bundles=frozenset(DEFAULT_BUNDLES),
        tool={},
        files=frozenset(),
        setup=None,
    )
