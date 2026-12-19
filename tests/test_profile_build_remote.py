"""A build against a remote engine takes the path a local build takes, seeded from origin.

`tests/test_profile_build.py` runs the local engine through `make`. A remote engine needs an
instance to resolve, which a disposable checkout has none of, so these cases run
`container.sh build` as `make` would, with the selection it exports, and a stand-in resolver that
says the engine is an EC2 or an SSH one. The stand-ins for `docker` and `devcontainer` record what
the build asked of the engine, so what is observed is which volume was seeded from where, what the
container was told, and that no value of a credential or of `shell.env` is on a command line.
"""

from __future__ import annotations

import json
import os
import shutil
import uuid
from pathlib import Path

import pytest
from build_support import LOCAL_CONTEXT, PROJECT, answer_a_build, checkout, head_of
from conftest import _synthetic_instance_id
from docker_stub import Call, StubKit, run
from profile_select_support import git, profile_file, profiles_repo, pushed, valid_documents

PROFILE = "demo"
WORKSPACE_VOLUME = f"{PROJECT}-{PROFILE}"
ORIGIN = "https://git.example.invalid/team/general-dev.git"
REMOTE_CONTEXT = "remote-engine-context"
SSM_PREFIX = "/devcontainer/instance-prefix"

# A shell.env as a developer keeps it, and what the remote transform makes of it: HOST_PROXY off,
# the proxy and the host PATH dropped, comments and blank lines removed.
SENTINEL = f"seed-sentinel-{uuid.uuid4().hex}"
SHELL_ENV = (
    "# the developer's own file\n"
    "export HOST_PROXY='true'\n"
    "export HTTP_PROXY='http://host.docker.internal:3128'\n"
    'export PATH="$HOME/.asdf/shims:$PATH"\n'
    f"export SEED_SENTINEL='{SENTINEL}'\n"
    "\n"
    "export KEPT_LAST='yes'\n"
)
TRANSFORMED = (
    f"export HOST_PROXY='false'\nexport SEED_SENTINEL='{SENTINEL}'\nexport KEPT_LAST='yes'\n"
)


def _resolver_block(kind: str, certs_dir: Path) -> str:
    """What `resolve-instance` prints for an engine of `kind`: the address block, kind-shaped.

    The certificate directory holds the EC2 instance id the instance is linked to, which a build
    for an EC2 engine requires before it makes any docker call.
    """
    certs_dir.mkdir()
    (certs_dir / "instance-id").write_text(_synthetic_instance_id(17) + "\n", encoding="utf-8")
    common = f"INSTANCE=an-instance\nDOCKER_CONTEXT={REMOTE_CONTEXT}\nCERTS_DIR={certs_dir}\n"
    if kind == "ssh":
        return (
            f"{common}KIND=ssh\nENGINE_HOST=engine.example.invalid\nENGINE_PORT=22\n"
            "ENGINE_USER=dev\nENGINE_DOCKER_ADDR=/var/run/docker.sock\n"
            "ENGINE_ENDPOINT=ssh://dev@engine.example.invalid:22\n"
        )
    return f"{common}PARAMETER_PREFIX={SSM_PREFIX}/\n"


def _resolver_bin(tmp_path: Path, block: str) -> Path:
    """A directory whose `python3` answers `resolve-instance` with `block`, else runs python3."""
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


class RemoteBuild:
    """A checkout with an origin this machine has a credential for, and one `build` run on it."""

    def __init__(
        self, tmp_path: Path, kind: str, *, branch_on_origin: bool = True, **env: str
    ) -> None:
        self.kit = StubKit(tmp_path)
        answer_a_build(self.kit)
        self.kit.docker.answer("context", "show", stdout=f"{REMOTE_CONTEXT}\n")
        self.root = checkout(tmp_path, SHELL_ENV)
        self.secret = f"secret-{uuid.uuid4().hex}"
        git(self.root, "remote", "add", "origin", ORIGIN)
        self.branch = git(self.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
        if branch_on_origin:
            git(self.root, "update-ref", f"refs/remotes/origin/{self.branch}", head_of(self.root))
        git(
            self.root,
            "config",
            "credential.helper",
            f"!f() {{ echo username=builder; echo password={self.secret}; }}; f",
        )
        profiles = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
        environment = self.kit.environment(
            LOCAL_DOCKER_CONTEXT=LOCAL_CONTEXT,
            REPO_SHELL_ENV=str(tmp_path / "no-shell-env"),
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_CONFIG_NOSYSTEM="1",
            PROFILE=PROFILE,
            PROFILE_FILE=str(profile_file(profiles, PROFILE)),
            PROFILE_REF="a-ref",
            WORKSPACE_VOLUME=WORKSPACE_VOLUME,
            CLAUDE_VOLUME=f"{WORKSPACE_VOLUME}-claude",
            SKIP_SECRETS_CHECK="1",
            **env,
        )
        resolver = _resolver_bin(tmp_path, _resolver_block(kind, tmp_path / "certs"))
        environment["PATH"] = os.pathsep.join(
            [str(self.kit.bin_dir), str(resolver), os.environ["PATH"]]
        )
        script = self.root / ".devcontainer" / "remote-docker" / "container.sh"
        self.done = run(["bash", str(script), "build"], environment, cwd=self.root)

    def runs(self) -> list[Call]:
        """Every `docker run` the build made."""
        return [call for call in self.kit.docker.calls() if "run" in call.argv[:3]]

    def override(self) -> dict[str, object]:
        kept = next(
            call.files["--override-config"]
            for call in self.kit.devcontainer.calls()
            if call.argv[:1] == ("up",)
        )
        document = json.loads(kept)
        assert isinstance(document, dict)
        return {str(key): value for key, value in document.items()}

    def container_env(self) -> dict[str, object]:
        env = self.override()["containerEnv"]
        assert isinstance(env, dict)
        return {str(key): value for key, value in env.items()}


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_remote_workspace_is_cloned_from_origin_with_the_credential_on_stdin(
    tmp_path: Path, kind: str
) -> None:
    build = RemoteBuild(tmp_path, kind)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    (clone,) = [call for call in build.runs() if call.stdin and "clone" in call.stdin]
    assert clone.stdin is not None
    assert f"clone --branch '{build.branch}' '{ORIGIN}'" in clone.stdin
    assert build.secret in clone.stdin, "the credential reaches the clone on its standard input"
    assert f"{WORKSPACE_VOLUME}:" in " ".join(clone.argv)
    assert not any(f"{build.root}:" in word for word in clone.argv), (
        "a remote engine cannot read this checkout, so it is not mounted"
    )
    for stub in (build.kit.docker, build.kit.devcontainer, build.kit.code):
        for call in stub.calls():
            assert build.secret not in call.line, f"the credential is in an argument: {call.line}"
    assert build.secret not in build.done.stdout + build.done.stderr


def test_an_ssh_engine_is_given_the_transformed_shell_env_and_no_profile_map(
    tmp_path: Path,
) -> None:
    build = RemoteBuild(tmp_path, "ssh")

    assert build.done.returncode == 0, build.done.stderr[-800:]
    seeds = [call for call in build.runs() if call.stdin == TRANSFORMED]
    assert len(seeds) == 1, "the remote flavor of shell.env is seeded, once, on standard input"
    assert all("aws-profile-map" not in call.line for call in build.kit.docker.calls())
    assert all("aws-profile-map" not in (call.stdin or "") for call in build.kit.docker.calls()), (
        "no profile map rides in with it"
    )
    assert build.container_env()["DEVCONTAINER_SSM_PREFIX"] == ""
    assert "DEVCONTAINER_ENGINE_KIND" not in build.container_env()


def test_an_ec2_engine_is_told_its_prefix_and_seeded_nothing_of_shell_env(tmp_path: Path) -> None:
    build = RemoteBuild(tmp_path, "ec2")

    assert build.done.returncode == 0, build.done.stderr[-800:]
    assert [call for call in build.runs() if call.stdin in (SHELL_ENV, TRANSFORMED)] == [], (
        "its container bootstraps shell.env from Parameter Store at postCreate"
    )
    assert build.container_env()["DEVCONTAINER_SSM_PREFIX"] == SSM_PREFIX


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_remote_build_is_one_override_config_with_the_profiles_names(
    tmp_path: Path, kind: str
) -> None:
    build = RemoteBuild(tmp_path, kind)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    override = build.override()
    assert override["workspaceMount"] == f"source={WORKSPACE_VOLUME},target=/workspaces,type=volume"
    assert override["runArgs"] == [
        "--name",
        WORKSPACE_VOLUME,
        "--label",
        f"devcontainer.project={PROJECT}",
        "--label",
        f"devcontainer.profile={PROFILE}",
        "--label",
        "devcontainer.profile.ref=a-ref",
    ]
    (up,) = [call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)]
    assert "--override-config" in up.argv
    assert ("--id-label", f"devcontainer.profile={PROFILE}") in zip(
        up.argv, up.argv[1:], strict=False
    )


def test_a_remote_build_refuses_a_branch_that_is_not_on_origin(tmp_path: Path) -> None:
    build = RemoteBuild(tmp_path, "ssh", branch_on_origin=False)

    assert build.done.returncode != 0
    assert f"Branch '{build.branch}' does not exist on origin" in build.done.stderr
    assert [line for line in build.kit.docker.lines() if "volume create" in line] == []
    assert build.kit.devcontainer.calls() == [], "it stopped before the CLI was reached"
