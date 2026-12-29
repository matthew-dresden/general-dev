"""What a suite needs to run a build: a checkout, the stand-ins' answers, and a make
run.

A build reads three things the repository's own checkout supplies: the scripts it runs,
the git state of the checkout it seeds the container's workspace from, and the files
that are not tracked (`shell.env`). A case about a build cannot run in the checkout that
runs the test suite, because what that checkout's `.devcontainer` has uncommitted at the
moment, which is the very thing a developer is editing, decides whether a build
proceeds. `checkout` makes a disposable one: the files a build runs, copied as they are
now and committed, in a folder whose name is not the project's.

`answer_a_build` gives the stand-ins the answers a first build gets: no volume exists,
the devcontainer CLI reads a configuration, and its `up` succeeds. A case overrides what
it is about.

`base_configuration` is the shape of `devcontainer read-configuration`'s answer, shared
by the suite of the override command and the suites that run a build. `Build` is a
checkout, a profiles repository and the answers of a first build, with `make` run over
it, for the suites of the targets that build and the ones that act on what a build made.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from conftest import _synthetic_instance_id
from docker_stub import Call, StubKit, command_timeout, run
from gd_kit.executables import resolve_executable
from gd_kit.profile.bundles import CORE
from gitfixtures import generated_root, init_repo, rev_parse
from profile_select_support import (
    git,
    profile_file,
    profiles_repo,
    pushed,
    valid_documents,
)
from profile_support import changed, fixture_document
from python_stand_in import StandInCall, StandInPython

_ROOT = Path(__file__).resolve().parents[1]

# The folder of this repository's own container definition: the static
# `devcontainer.json`, which holds the core features, and the `bundles` folder beside
# it, one file for each optional bundle.
REPO_CONFIG_DIR = _ROOT / ".devcontainer"

# The committed copy of the `features` block of this checkout's own devcontainer.json,
# which is the core: ids and options, so a change to the core's features shows in a diff
# of this file. It is rewritten by the command `docs/devcontainer.md` names and never by
# a test.
CORE_GOLDEN_FEATURES = Path(__file__).resolve().parent / "data" / "core-features.json"

# The functions and constants the scripts of a build share, which a case reads from the
# file and does not copy.
REMOTE_DOCKER_LIB = REPO_CONFIG_DIR / "remote-docker" / "lib.sh"


def lib_constant(name: str) -> str:
    """The value `lib.sh` gives the constant `name`."""
    done = run(
        [
            "bash",
            "-c",
            '. "$1" && printf %s "${!2}"',
            "bash",
            str(REMOTE_DOCKER_LIB),
            name,
        ],
        {"PATH": os.environ["PATH"]},
        cwd=_ROOT,
    )
    assert done.returncode == 0, f"lib.sh defines no {name}: {done.stderr.strip()}"
    assert done.stdout, f"lib.sh gives {name} no value"
    return done.stdout


# What a build runs, relative to the repository root.
_COPIED = (
    "Makefile",
    ".devcontainer",
    ".claude/plugins/devcontainer/scripts",
    "packages/gd-kit/src",
)

# The one literal the plan pins: every container, volume and label is named for it.
PROJECT = "general-dev"

# What a checkout of this repository sits in on a developer's machine, in a folder that
# is not called `general-dev`. Nothing a build names may depend on it. `CONFIG_DIR` is
# the path the base configuration says it was read from, which is not a folder here: a
# case that builds over a config folder makes one with `a_checkout_config`.
CHECKOUT = "some-other-checkout"
CONFIG_DIR = f"/Users/developer/{CHECKOUT}/.devcontainer"

WORKSPACES_ROOT = "/workspaces"
CLAUDE_STATE_DIR = "/home/vscode/.claude-state"
# The two mount targets the override puts a profile's VS Code volumes over (issue
# #108). The retired static pair mounted these same targets on every profile.
VSCODE_SERVER_TARGET = "/home/vscode/.vscode-server/bin"
VSCODE_EXTENSIONS_TARGET = "/home/vscode/.vscode-server/extensionsCache"

# The local engine's context in these runs, set so a developer's own configuration
# cannot decide it.
LOCAL_CONTEXT = "stub-local"

# What `docker volume inspect` says for a volume that does not exist.
NO_SUCH_VOLUME = "Error: No such volume\n"

# The format a volume is asked its persist label with, which a case answers to say what
# it holds.
PERSIST_LABEL_FORMAT = '{{index .Labels "devcontainer.persist"}}'

# The subcommands of `devcontainer_config.cli` that act on a Mac and a container, which
# a suite about a build or a target answers with a stand-in `python3` and does not run.
PROFILE_COMMANDS = ("profile-push", "profile-verify", "profile-diff", "creds-init")

# The context a remote engine's docker answers to.
REMOTE_CONTEXT = "remote-engine-context"

# The container a build leaves, as the engine's stand-in names it once the build has
# made it.
BUILT_CONTAINER = "built-container-id"

# The origin a pinned build clones, which this machine's credential helper holds a
# credential for, and the subcommand of `devcontainer_config.cli` that resolves a
# profile's `tool_ref` against it.
ORIGIN_URL = "https://git.example.invalid/team/general-dev.git"
TOOL_RESOLVE = "tool-resolve"

# The subcommand of `devcontainer_config.cli` a build materializes the subset of the
# committed feature lockfile with, recorded so a case can say which lock and which
# override a build materialized it from.
LOCK_SUBSET = "lock-subset"

# What the resolver stand-in records of each call it answers: its standard input, and
# whether git was told that it may not prompt.
TOOL_RESOLVE_ENVIRONMENT = ("GIT_TERMINAL_PROMPT",)

# The profile most cases are about, and the names a build gives its volumes.
PROFILE = "demo"
WORKSPACE_VOLUME = f"{PROJECT}-{PROFILE}"
CLAUDE_VOLUME = f"{PROJECT}-{PROFILE}-claude"

# A shell.env as a developer keeps it: comments, a proxy, a host-specific PATH. The
# remote transform drops every one of these lines, and the local seed is to leave all of
# them as they are.
SHELL_ENV_VALUE = f"seed-sentinel-{uuid.uuid4().hex}"
SHELL_ENV = (
    "# the developer's own file\n"
    "export HOST_PROXY='true'\n"
    "export HTTP_PROXY='http://host.docker.internal:3128'\n"
    'export PATH="$HOME/.asdf/shims:$PATH"\n'
    f"export SEED_SENTINEL='{SHELL_ENV_VALUE}'\n"
    "\n"
    "export KEPT_LAST='yes'\n"
)


def read_features(path: Path) -> dict[str, object]:
    """The object under `features` in the JSON file `path`, which is empty when the file
    holds no `features` key (a bundle whose tools are not a feature's has none); the
    case fails naming the file if it is not there or `features` is not an object."""
    assert path.is_file(), f"{path} does not exist"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{path} is not a JSON object"
    features = document.get("features", {})
    assert isinstance(features, dict), f"{path} holds no object under 'features'"
    return {str(feature): options for feature, options in features.items()}


def static_features() -> dict[str, object]:
    """The `features` the repository's static `devcontainer.json` holds, which
    `read-configuration` prints under `configuration`: the core, since every bundle has
    a file of its own."""
    return read_features(REPO_CONFIG_DIR / "devcontainer.json")


def bundle_features(name: str) -> dict[str, object]:
    """The features the repository's file for the bundle `name` installs."""
    return read_features(REPO_CONFIG_DIR / "bundles" / f"{name}.json")


def bundle_document(name: str) -> dict[str, object]:
    """The JSON object in the repository's file for the bundle `name`."""
    path = REPO_CONFIG_DIR / "bundles" / f"{name}.json"
    assert path.is_file(), f"{path} does not exist"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{path} is not a JSON object"
    return {str(key): value for key, value in document.items()}


def _vscode_of(document: Mapping[str, object]) -> dict[str, object]:
    customizations = document.get("customizations", {})
    assert isinstance(customizations, dict), "`customizations` is not an object"
    vscode = customizations.get("vscode", {})
    assert isinstance(vscode, dict), "`customizations.vscode` is not an object"
    return {str(key): value for key, value in vscode.items()}


def bundle_pipx(name: str) -> list[str]:
    """The pipx tools the repository's file for the bundle `name` adds, as the file
    lists them."""
    tools = bundle_document(name).get("pipx", [])
    assert isinstance(tools, list), f"the `pipx` of {name} is not a list"
    return [str(tool) for tool in tools]


def bundle_extensions(name: str) -> list[str]:
    """The extensions the repository's file for the bundle `name` lists, `-` entries
    included."""
    extensions = _vscode_of(bundle_document(name)).get("extensions", [])
    assert isinstance(extensions, list), f"the extensions of {name} are not a list"
    return [str(extension) for extension in extensions]


def bundle_settings(name: str) -> dict[str, object]:
    """The settings the repository's file for the bundle `name` holds."""
    settings = _vscode_of(bundle_document(name)).get("settings", {})
    assert isinstance(settings, dict), f"the settings of {name} are not an object"
    return {str(key): value for key, value in settings.items()}


def feature_basename(feature_id: str) -> str:
    """The name that ends a feature's id: `ghcr.io/x/features/python:1` is `python`."""
    return feature_id.rsplit("/", 1)[1].split(":")[0]


def core_features() -> dict[str, object]:
    """The static file's features that gd-kit's `CORE` names, as `read-configuration`
    prints them for a checkout whose file holds the core and nothing more."""
    return {
        feature_id: options
        for feature_id, options in static_features().items()
        if feature_basename(feature_id) in CORE
    }


def core_customizations() -> dict[str, object]:
    """The `customizations` the repository's static `devcontainer.json` holds, which
    `read-configuration` prints under `configuration`: the extensions and the settings
    of the core, since every bundle holds its own in its file."""
    document = json.loads(
        (REPO_CONFIG_DIR / "devcontainer.json").read_text(encoding="utf-8")
    )
    assert isinstance(document, dict), "devcontainer.json is not a JSON object"
    customizations = document.get("customizations")
    assert isinstance(customizations, dict), (
        "devcontainer.json holds no `customizations`"
    )
    return {str(key): value for key, value in customizations.items()}


def core_golden_features() -> dict[str, object]:
    """The whole `features` block of this checkout's core, as committed."""
    document = json.loads(CORE_GOLDEN_FEATURES.read_text(encoding="utf-8"))
    assert isinstance(document, dict), f"{CORE_GOLDEN_FEATURES} is not a JSON object"
    return {str(feature): options for feature, options in document.items()}


def a_checkout_config(tmp_path: Path, folder: str = CHECKOUT) -> Path:
    """The `.devcontainer` folder of a checkout named by `folder` under `tmp_path`.

    It holds a copy of this repository's bundle files and Dockerfile, which is what a
    build reads beside `devcontainer.json`, in a folder that is not called
    `general-dev`, so a case that builds over it shows that nothing a build names
    depends on the folder of the checkout. `folder` names that folder, so a case can
    make two checkouts whose folders are named apart.
    """
    config = tmp_path / folder / ".devcontainer"
    shutil.copytree(REPO_CONFIG_DIR / "bundles", config / "bundles")
    shutil.copy2(REPO_CONFIG_DIR / "Dockerfile", config / "Dockerfile")
    return config


def base_configuration(**configuration: object) -> dict[str, object]:
    """What `devcontainer read-configuration` prints for a checkout in `CHECKOUT`.

    The keys are the ones the repository's `devcontainer.json` sets, resolved for a
    checkout whose folder is not called `general-dev`, which is what an old file made of
    the folder name gave. `configuration` replaces keys of the resolved config.
    """
    resolved: dict[str, object] = {
        "configFilePath": {
            "$mid": 1,
            "path": f"{CONFIG_DIR}/devcontainer.json",
            "scheme": "file",
        },
        "name": "devcontainer",
        "remoteUser": "vscode",
        "build": {"dockerfile": "Dockerfile"},
        "features": core_features(),
        "customizations": core_customizations(),
        "workspaceFolder": f"/workspaces/{CHECKOUT}",
        "shutdownAction": "none",
        "containerEnv": {"KEPT": "from the base"},
        "runArgs": [
            "--name",
            f"{CHECKOUT}-0123456789ab",
            "--label",
            f"devcontainer.project={CHECKOUT}",
        ],
        "postCreateCommand": "bash .devcontainer/postcreate-wrapper.sh",
    }
    resolved.update(configuration)
    return {
        "configuration": resolved,
        "workspace": {"workspaceFolder": f"/Users/{CHECKOUT}"},
    }


def checkout(tmp_path: Path, shell_env: str = "") -> Path:
    """A git repository a build can run in, with `shell.env` beside it and not tracked.

    It holds the files `_COPIED` names, as they are in this checkout now, committed on
    one branch. `shell_env` is the text of the untracked `shell.env` the local seed
    carries into the container.
    """
    root = generated_root(tmp_path)
    for relative in _COPIED:
        source = _ROOT / relative
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(
                source, target, ignore=shutil.ignore_patterns("__pycache__")
            )
        else:
            shutil.copy2(source, target)
    init_repo(root)
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "add", "--all"],
        check=True,
        capture_output=True,
        timeout=command_timeout(),
    )
    subprocess.run(
        [
            resolve_executable("git"),
            "-C",
            str(root),
            "commit",
            "-m",
            "the build's files",
        ],
        check=True,
        capture_output=True,
        timeout=command_timeout(),
    )
    (root / "shell.env").write_text(shell_env, encoding="utf-8")
    return root


def head_of(root: Path) -> str:
    """The commit `root` is at."""
    return rev_parse(root, "HEAD")


@dataclass(frozen=True)
class Resolution:
    """What the resolver tells a build about a profile's `tool_ref`, and the folder it
    exported.

    `config_root` is the folder that holds `.devcontainer/` at `commit`, as the resolver
    exports it under its cache; `lines` is what `tool-resolve` prints for it.
    """

    ref: str
    kind: str
    commit: str
    config_root: Path

    @property
    def lines(self) -> str:
        return (
            f"TOOL_REF={self.ref}\nTOOL_KIND={self.kind}\n"
            f"TOOL_COMMIT={self.commit}\nTOOL_CONFIG_ROOT={self.config_root}\n"
        )


def resolution_of(tmp_path: Path, ref: str, kind: str = "tag") -> Resolution:
    """The resolution of `ref`, with a copy of this repository's `.devcontainer`
    exported for it."""
    commit = uuid.uuid4().hex + uuid.uuid4().hex[:8]
    config_root = tmp_path / "tool-cache" / "export" / commit
    shutil.copytree(
        REPO_CONFIG_DIR,
        config_root / ".devcontainer",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    return Resolution(ref, kind, commit, config_root)


def pinned_documents(tool_ref: str, *names: str) -> dict[str, object]:
    """A valid profile document for each of `names`, on the local engine, pinned to
    `tool_ref`."""
    return {
        name: changed(
            fixture_document(), (("engine",), "local"), (("tool_ref",), tool_ref)
        )
        for name in names
    }


def allow_origin(root: Path, secret: str) -> None:
    """Give the checkout `root` an origin, and a credential helper that holds `secret`
    for it."""
    git(root, "remote", "add", "origin", ORIGIN_URL)
    git(
        root,
        "config",
        "credential.helper",
        f"!f() {{ echo username=builder; echo password={secret}; }}; f",
    )


def answer_a_build(
    kit: StubKit, configuration: Mapping[str, object] | None = None
) -> None:
    """What a first build is told: no volume exists, and the devcontainer CLI reads
    `configuration`.

    `devcontainer up` and every call no rule names succeed, and the override
    configuration a build hands `up` is kept, since a build deletes it when it ends.
    """
    kit.docker.answer("volume", "inspect", returncode=1, stderr=NO_SUCH_VOLUME)
    # The container exists once `devcontainer up` has succeeded: a build that looks for
    # its container afterwards finds it, and one that looks before, or after an `up`
    # that failed, finds none.
    kit.docker.answer(
        "ps", "-aq", stdout=f"{BUILT_CONTAINER}\n", after=("devcontainer", "up")
    )
    kit.devcontainer.answer(
        "read-configuration",
        stdout=json.dumps(
            base_configuration() if configuration is None else configuration
        )
        + "\n",
    )
    kit.devcontainer.keep_file_after("--override-config")


def make_invocation(
    kit: StubKit, root: Path, *arguments: str, **env: str
) -> tuple[list[str], dict[str, str]]:
    """The command and the environment of `make <arguments>` over the checkout `root`.

    The environment holds the stand-ins' PATH, HOME and what the case gives, and git is
    configured by the repositories alone: no variable of the session decides what a
    build does. A case that needs the process itself, to signal it, starts the command;
    the others use `make_in`.
    """
    make = shutil.which("make")
    assert make is not None, (
        "make must be installed on the machine running this test suite"
    )
    environment = kit.environment(
        LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT,
        REPO_SHELL_ENV=str(root.parent / f"no-shell-env-{uuid.uuid4().hex}"),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        **env,
    )
    return [make, "--no-print-directory", "-C", str(root), *arguments], environment


def make_in(
    kit: StubKit, root: Path, *arguments: str, **env: str
) -> subprocess.CompletedProcess[str]:
    """`make <arguments>` over the checkout `root`, with the stand-ins first on PATH."""
    argv, environment = make_invocation(kit, root, *arguments, **env)
    return run(argv, environment, cwd=root)


# make's exit status for a recipe that failed, and the line that says what the command
# behind it exited with.
MAKE_FAILED = 2
_ERROR_LINE = re.compile(r"\] Error (\d+)\s*$", re.MULTILINE)


def command_status(done: subprocess.CompletedProcess[str]) -> int:
    """The status the command behind a failed target exited with, from make's `Error N`
    line.

    make exits `MAKE_FAILED` whatever the command's status was, so the status is the one
    make prints and never make's own.
    """
    assert done.returncode == MAKE_FAILED, (
        f"make exited {done.returncode}, not {MAKE_FAILED}: {done.stderr[-400:]!r}"
    )
    found = _ERROR_LINE.findall(done.stderr)
    assert len(found) == 1, (
        f"make printed no single `Error N` line: {done.stderr[-400:]!r}"
    )
    return int(found[0])


class Build:
    """A checkout, a profiles repository holding `names`, and the answers of a first
    build.

    With `tool_ref` the profiles are pinned to it, the checkout has an origin that this
    machine holds a credential for (`secret`), and the resolver stand-in answers with
    `resolution`: the ref as a tag, a branch or a commit (`kind`), and an export of this
    repository's `.devcontainer`.
    """

    def __init__(
        self,
        tmp_path: Path,
        *names: str,
        shell_env: str = SHELL_ENV,
        answered: Sequence[str] = PROFILE_COMMANDS,
        tool_ref: str | None = None,
        kind: str = "tag",
    ) -> None:
        self.tmp_path = tmp_path
        self.kit = StubKit(tmp_path)
        self.python = StandInPython(
            tmp_path,
            (*answered, TOOL_RESOLVE, LOCK_SUBSET),
            watching=self.kit.devcontainer.log,
            timeline=self.kit.timeline_file,
            reading=(TOOL_RESOLVE,),
            environment=TOOL_RESOLVE_ENVIRONMENT,
        )
        answer_a_build(self.kit)
        self.root = checkout(tmp_path, shell_env)
        self.secret = f"secret-{uuid.uuid4().hex}"
        self.resolution: Resolution | None = None
        if tool_ref is None:
            documents = valid_documents(*(names or (PROFILE,)))
        else:
            documents = pinned_documents(tool_ref, *(names or (PROFILE,)))
            self.resolution = resolution_of(tmp_path, tool_ref, kind)
            self.python.answer(TOOL_RESOLVE, stdout=self.resolution.lines)
            allow_origin(self.root, self.secret)
        self.profiles = pushed(profiles_repo(tmp_path, documents))

    def invocation(
        self,
        target: str,
        profile: str = PROFILE,
        *,
        ahead: Path | None = None,
        env: Mapping[str, str] | None = None,
    ) -> tuple[list[str], dict[str, str]]:
        """The command and the environment of `make <target> PROFILE=<profile>` over the
        checkout.

        The profile commands are answered by `self.python`. `ahead` is a folder put
        first on PATH, before the stand-ins, for a case that stands in for one more
        command, and `env` is what the case adds to the environment.
        """
        folders = [str(self.python.directory), self.kit.environment()["PATH"]]
        if ahead is not None:
            folders.insert(0, str(ahead))
        return make_invocation(
            self.kit,
            self.root,
            target,
            f"PROFILE={profile}",
            GD_PROFILES_DIR=str(self.profiles),
            PATH=os.pathsep.join(folders),
            **(env or {}),
        )

    def make(
        self, target: str, profile: str = PROFILE, **env: str
    ) -> subprocess.CompletedProcess[str]:
        """`make <target> PROFILE=<profile>` over the checkout, run to its end."""
        argv, environment = self.invocation(target, profile, env=env)
        return run(argv, environment, cwd=self.root)

    def pushes(self) -> list[StandInCall]:
        """Every push of a profile the run asked for, which the stand-in answered."""
        return self.python.calls("profile-push")

    def timeline(self) -> list[tuple[str, str]]:
        """Every call of the stand-ins, in order, as the command and the argv joined by
        spaces."""
        return [(command, call.line) for command, call in self.kit.timeline()]

    def up(self) -> Call:
        """The one `devcontainer up` the build ran."""
        ups = [
            call for call in self.kit.devcontainer.calls() if call.argv[:1] == ("up",)
        ]
        assert len(ups) == 1, f"a build runs devcontainer up once: {self.timeline()!r}"
        return ups[0]

    def override(self) -> dict[str, object]:
        """The override configuration the build handed `devcontainer up`."""
        kept = self.up().files["--override-config"]
        document = json.loads(kept)
        assert isinstance(document, dict)
        return {str(key): value for key, value in document.items()}


def engine_changes(kit: StubKit, before: int | None = None) -> list[str]:
    """What the run asked of the engine that creates, starts, runs in or removes
    anything.

    Each call is one line, in order, without the context of the engine. A run that
    stopped before it touched the engine has none, which is what a case about a refusal
    asserts. `before` limits it to the first calls of the run, as many as a stand-in
    counted when it was called.
    """
    changes = []
    for _, call in kit.timeline()[:before]:
        words = call.line.removeprefix(f"--context {LOCAL_CONTEXT} ").split()
        if not words:
            continue
        if words[0] in {"rm", "rmi", "run", "start", "stop", "restart"} or words[
            :2
        ] in (
            ["volume", "rm"],
            ["volume", "create"],
        ):
            changes.append(" ".join(words))
    return changes


def resolver_block(kind: str, certs_dir: Path) -> str:
    """What `resolve-instance` prints for an engine of `kind`: the address block,
    kind-shaped.

    The certificate directory holds the EC2 instance id the instance is linked to, which
    a run against an EC2 engine requires before it makes any docker call. An azure
    engine has no EC2 id behind it, so its block answers with an empty certificate
    directory.
    """
    certs_dir.mkdir()
    if kind != "azure":
        (certs_dir / "instance-id").write_text(
            _synthetic_instance_id(17) + "\n", encoding="utf-8"
        )
    common = (
        f"INSTANCE=an-instance\nDOCKER_CONTEXT={REMOTE_CONTEXT}\n"
        f"CERTS_DIR={certs_dir}\n"
    )
    if kind == "azure":
        return f"{common}KIND=azure\n"
    if kind == "ssh":
        return (
            f"{common}KIND=ssh\nENGINE_HOST=engine.example.invalid\nENGINE_PORT=22\n"
            "ENGINE_USER=dev\nENGINE_DOCKER_ADDR=/var/run/docker.sock\n"
            "ENGINE_ENDPOINT=ssh://dev@engine.example.invalid:22\n"
        )
    return common


def resolver_bin(tmp_path: Path, block: str) -> Path:
    """A directory whose `python3` answers `resolve-instance` with `block`, else runs
    python3."""
    real = shutil.which("python3")
    assert real is not None, "python3 must be installed to run this suite"
    bin_dir = tmp_path / "resolver-bin"
    bin_dir.mkdir()
    fake = bin_dir / "python3"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]'
        ' && [ "$3" = "resolve-instance" ]; then\n'
        "  cat <<'BLOCK'\n"
        f"{block}"
        "BLOCK\n"
        "  exit 0\n"
        "fi\n"
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return bin_dir


def ec2_settings() -> dict[str, str]:
    """The region and the profile an EC2 engine takes from this machine, generated for
    the case.

    Neither has a default, so a run against an EC2 engine stops without both: a case
    that runs one gives these, as a developer's `shell.env` or exports would.
    """
    return {
        "REMOTE_AWS_REGION": f"region-{uuid.uuid4().hex[:6]}",
        "REMOTE_AWS_PROFILE": f"profile-{uuid.uuid4().hex[:6]}",
    }


def remote_environment(
    tmp_path: Path,
    kit: StubKit,
    profiles: Path,
    kind: str,
    python: StandInPython | None = None,
    **env: str,
) -> dict[str, str]:
    """The environment `make` would give `container.sh` for a profile on a remote engine
    of `kind`.

    A disposable checkout has no instance to resolve, so a stand-in resolver says the
    engine is an EC2 or an SSH one, and the selection `make` would have exported is
    given directly. `docker context show` answers the remote context. With `python`, its
    directory is first on PATH, so a push of the profile is answered by the stand-in.
    The profile has no `tool_ref` unless `env` gives `TOOL_REF`, which is the selection
    key that says so. An EC2 engine also gets the region and the profile
    (`ec2_settings`) that this machine supplies; `env` may replace them.
    """
    kit.docker.answer("context", "show", stdout=f"{REMOTE_CONTEXT}\n")
    settings = ec2_settings() if kind == "ec2" else {}
    environment = kit.environment(
        LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT,
        REPO_SHELL_ENV=str(tmp_path / "no-shell-env"),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        PROFILE=PROFILE,
        PROFILE_FILE=str(profile_file(profiles, PROFILE)),
        PROFILE_REF="a-ref",
        WORKSPACE_VOLUME=WORKSPACE_VOLUME,
        CLAUDE_VOLUME=CLAUDE_VOLUME,
        VSCODE_SERVER_VOLUME=f"vscode-server-{PROJECT}-{PROFILE}",
        VSCODE_EXTENSIONS_VOLUME=f"vscode-extensions-cache-{PROJECT}-{PROFILE}",
        SKIP_SECRETS_CHECK="1",
        **{"TOOL_REF": "", **settings, **env},
    )
    resolver = resolver_bin(tmp_path, resolver_block(kind, tmp_path / "certs"))
    directories = [str(kit.bin_dir), str(resolver), os.environ["PATH"]]
    if python is not None:
        directories.insert(0, str(python.directory))
    environment["PATH"] = os.pathsep.join(directories)
    return environment


def container_sh(
    root: Path,
    command: str,
    environment: Mapping[str, str],
    shell: str = "bash",
) -> subprocess.CompletedProcess[str]:
    """`container.sh <command>` of the checkout `root`, run as `make` would run it, by
    `shell`, which is the first bash on the PATH of `environment` unless a case names
    another."""
    script = root / ".devcontainer" / "remote-docker" / "container.sh"
    return run([shell, str(script), command], environment, cwd=root)
