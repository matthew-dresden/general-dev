"""What a suite needs to run a build: a checkout, the stand-ins' answers, and a make run.

A build reads three things the repository's own checkout supplies: the scripts it runs, the git
state of the checkout it seeds the container's workspace from, and the files that are not tracked
(`shell.env`). A case about a build cannot run in the checkout that runs the test suite, because
what that checkout's `.devcontainer` has uncommitted at the moment, which is the very thing a
developer is editing, decides whether a build proceeds. `checkout` makes a disposable one: the
files a build runs, copied as they are now and committed, in a folder whose name is not the
project's.

`answer_a_build` gives the stand-ins the answers a first build gets: no volume exists, the
devcontainer CLI reads a configuration, and its `up` succeeds. A case overrides what it is about.

`base_configuration` is the shape of `devcontainer read-configuration`'s answer, shared by the suite
of the override command and the suites that run a build.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from collections.abc import Mapping
from pathlib import Path

from docker_stub import StubKit, run
from gitfixtures import generated_root, init_repo, rev_parse

_ROOT = Path(__file__).resolve().parents[1]

# What a build runs, relative to the repository root.
_COPIED = (
    "Makefile",
    ".devcontainer",
    ".claude/plugins/devcontainer/scripts",
    "packages/gd-kit/src",
)

# The one literal the plan pins: every container, volume and label is named for it.
PROJECT = "general-dev"

# What a checkout of this repository sits in on a developer's machine, in a folder that is not
# called `general-dev`. Nothing a build names may depend on it.
CHECKOUT = "some-other-checkout"
CONFIG_DIR = f"/Users/developer/{CHECKOUT}/.devcontainer"

WORKSPACES_ROOT = "/workspaces"
CLAUDE_STATE_DIR = "/home/vscode/.claude-state"
SERVER_VOLUMES = (
    ("vscode-server-general-dev", "/home/vscode/.vscode-server/bin"),
    ("vscode-extensions-cache-general-dev", "/home/vscode/.vscode-server/extensionsCache"),
)

# The local engine's context in these runs, set so a developer's own configuration cannot decide it.
LOCAL_CONTEXT = "stub-local"

# What `docker volume inspect` says for a volume that does not exist.
NO_SUCH_VOLUME = "Error: No such volume\n"


def base_configuration(**configuration: object) -> dict[str, object]:
    """What `devcontainer read-configuration` prints for a checkout in `CHECKOUT`.

    The keys are the ones the repository's `devcontainer.json` sets, resolved for a checkout whose
    folder is not called `general-dev`, which is what an old file made of the folder name gave.
    `configuration` replaces keys of the resolved config.
    """
    resolved: dict[str, object] = {
        "configFilePath": {"$mid": 1, "path": f"{CONFIG_DIR}/devcontainer.json", "scheme": "file"},
        "name": "devcontainer",
        "remoteUser": "vscode",
        "build": {"dockerfile": "Dockerfile"},
        "workspaceFolder": f"/workspaces/{CHECKOUT}",
        "shutdownAction": "none",
        "containerEnv": {"KEPT": "from the base"},
        "runArgs": [
            "--name",
            f"{CHECKOUT}-0123456789ab",
            "--label",
            f"devcontainer.project={CHECKOUT}",
        ],
        "mounts": [
            {"type": "volume", "source": source, "target": target}
            for source, target in SERVER_VOLUMES
        ],
        "postCreateCommand": "bash .devcontainer/postcreate-wrapper.sh",
    }
    resolved.update(configuration)
    return {"configuration": resolved, "workspace": {"workspaceFolder": f"/Users/{CHECKOUT}"}}


def checkout(tmp_path: Path, shell_env: str = "") -> Path:
    """A git repository a build can run in, with `shell.env` beside it and not tracked.

    It holds the files `_COPIED` names, as they are in this checkout now, committed on one branch.
    `shell_env` is the text of the untracked `shell.env` the local seed carries into the container.
    """
    root = generated_root(tmp_path)
    for relative in _COPIED:
        source = _ROOT / relative
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            shutil.copy2(source, target)
    init_repo(root)
    subprocess.run(["git", "-C", str(root), "add", "--all"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(root), "commit", "-m", "the build's files"],
        check=True,
        capture_output=True,
    )
    (root / "shell.env").write_text(shell_env, encoding="utf-8")
    return root


def head_of(root: Path) -> str:
    """The commit `root` is at."""
    return rev_parse(root, "HEAD")


def answer_a_build(kit: StubKit, configuration: Mapping[str, object] | None = None) -> None:
    """What a first build is told: no volume exists, and the devcontainer CLI reads `configuration`.

    `devcontainer up` and every call no rule names succeed, and the override configuration a build
    hands `up` is kept, since a build deletes it when it ends.
    """
    kit.docker.answer("volume", "inspect", returncode=1, stderr=NO_SUCH_VOLUME)
    kit.devcontainer.answer(
        "read-configuration",
        stdout=json.dumps(base_configuration() if configuration is None else configuration) + "\n",
    )
    kit.devcontainer.keep_file_after("--override-config")


def make_in(
    kit: StubKit, root: Path, *arguments: str, **env: str
) -> subprocess.CompletedProcess[str]:
    """`make <arguments>` over the checkout `root`, with the stand-ins first on PATH.

    The environment holds the stand-ins' PATH, HOME and what the case gives, and git is configured
    by the repositories alone: no variable of the session decides what a build does.
    """
    make = shutil.which("make")
    assert make is not None, "make must be installed on the machine running this test suite"
    environment = kit.environment(
        LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT,
        REPO_SHELL_ENV=str(root.parent / f"no-shell-env-{uuid.uuid4().hex}"),
        GIT_CONFIG_GLOBAL=os.devnull,
        GIT_CONFIG_NOSYSTEM="1",
        **env,
    )
    return run([make, "--no-print-directory", "-C", str(root), *arguments], environment, cwd=root)
