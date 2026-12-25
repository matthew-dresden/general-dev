"""A build against a remote engine takes the path a local build takes, seeded from
origin.

`tests/test_profile_build.py` runs the local engine through `make`. A remote engine
needs an instance to resolve, which a disposable checkout has none of, so these cases
run `container.sh build` as `make` would, with the selection it exports, and a stand-in
resolver that says the engine is an EC2 or an SSH one. The stand-ins for `docker` and
`devcontainer` record what the build asked of the engine, so what is observed is which
volume was seeded from where, what the container was told, and that no value of a
credential or of `shell.env` is on a command line.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import uuid
from pathlib import Path

import pytest
from build_support import (
    BUILT_CONTAINER,
    PROFILE,
    PROFILE_COMMANDS,
    PROJECT,
    SSM_PREFIX,
    TOOL_RESOLVE,
    TOOL_RESOLVE_ENVIRONMENT,
    WORKSPACE_VOLUME,
    Resolution,
    answer_a_build,
    checkout,
    container_sh,
    engine_changes,
    head_of,
    pinned_documents,
    remote_environment,
    resolution_of,
)
from conftest import _function_body
from docker_stub import Call, StubKit, command_timeout
from gitfixtures import commit_text
from profile_select_support import git, profiles_repo, pushed, valid_documents
from python_stand_in import StandInPython
from signed_commit_support import (
    OUTPUT_SETTINGS,
    commit_signed,
    set_output_setting,
    signing_key,
    verify_with,
)
from superseded_terms import hits_in

ORIGIN = "https://git.example.invalid/team/general-dev.git"
_CONTAINER_SH = (
    Path(__file__).resolve().parents[1]
    / ".devcontainer"
    / "remote-docker"
    / "container.sh"
)

# The commit a build has that origin lacks, and what no value of FORCE but 1 may skip.
UNPUSHED_FILE = "work/unpushed.txt"
UNPUSHED_SUBJECT = f"work not on origin {uuid.uuid4().hex}"
FORCE_VALUES_THAT_ARE_NOT_ONE = ("0", "true", "yes", "")

# What a seed is asked to hand the container user, so the case shows the variable is
# used.
SEED_UID_GID = "4242:4343"

# A release tag a profile pins, and what the resolver says when origin does not hold it.
REF = "devcontainer--v2.0.0"
REFUSAL = (
    f"ERROR: tool_ref '{REF}' is not on origin ({ORIGIN})\nCheck the spelling, or push "
    "it.\n"
)

# A shell.env as a developer keeps it, and what the remote transform makes of it:
# HOST_PROXY off, the proxy and the host PATH dropped, comments and blank lines removed.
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
    f"export HOST_PROXY='false'\nexport SEED_SENTINEL='{SENTINEL}'\nexport "
    "KEPT_LAST='yes'\n"
)


class RemoteBuild:
    """A checkout with an origin this machine has a credential for, and one `build` run
    on it."""

    def __init__(
        self,
        tmp_path: Path,
        kind: str,
        *,
        origin: bool = True,
        branch_on_origin: bool = True,
        tag_like_the_branch: bool = False,
        unpushed_commit: bool = False,
        signed_with: Path | None = None,
        output_setting: tuple[str, str] | None = None,
        shell_env: bool = True,
        seed_fails: bool = False,
        clone_fails: bool = False,
        origin_url: str = ORIGIN,
        tool_ref: str | None = None,
        tool_kind: str = "tag",
        refusal: str | None = None,
        credential_helper: str | None = None,
        shell: str = "bash",
        **env: str,
    ) -> None:
        if signed_with is not None and not unpushed_commit:
            raise ValueError(
                "signed_with signs the commit that unpushed_commit makes, and "
                "unpushed_commit is not set, so there is no commit to sign"
            )
        self.kit = StubKit(tmp_path)
        self.python = StandInPython(
            tmp_path,
            (*PROFILE_COMMANDS, TOOL_RESOLVE),
            watching=self.kit.devcontainer.log,
            timeline=self.kit.timeline_file,
            reading=(TOOL_RESOLVE,),
            environment=TOOL_RESOLVE_ENVIRONMENT,
        )
        self.resolution: Resolution | None = None
        if tool_ref is not None:
            env["TOOL_REF"] = tool_ref
            self.resolution = resolution_of(tmp_path, tool_ref, tool_kind)
            if refusal is None:
                self.python.answer(TOOL_RESOLVE, stdout=self.resolution.lines)
            else:
                self.python.answer(TOOL_RESOLVE, returncode=1, stderr=refusal)
        answer_a_build(self.kit)
        self.root = checkout(tmp_path, SHELL_ENV)
        if not shell_env:
            (self.root / "shell.env").unlink()
        if seed_fails:
            self.kit.docker.answer(
                "run", "sh", "-c", returncode=1, stderr="the seed failed\n"
            )
        if clone_fails:
            self.kit.docker.answer(
                "run", "sh", "-s", returncode=1, stderr="the clone failed\n"
            )
        self.secret = f"secret-{uuid.uuid4().hex}"
        if origin:
            git(self.root, "remote", "add", "origin", origin_url)
        self.branch = git(self.root, "rev-parse", "--abbrev-ref", "HEAD").strip()
        if tag_like_the_branch:
            git(self.root, "tag", self.branch)
        if branch_on_origin:
            git(
                self.root,
                "update-ref",
                f"refs/remotes/origin/{self.branch}",
                head_of(self.root),
            )
        if unpushed_commit:
            if signed_with is None:
                commit_text(
                    self.root, UNPUSHED_FILE, UNPUSHED_SUBJECT + "\n", UNPUSHED_SUBJECT
                )
            else:
                verify_with(self.root, signed_with)
                commit_signed(
                    self.root,
                    UNPUSHED_FILE,
                    UNPUSHED_SUBJECT + "\n",
                    UNPUSHED_SUBJECT,
                    signed_with,
                )
        if output_setting is not None:
            set_output_setting(self.root, output_setting)
        git(
            self.root,
            "config",
            "credential.helper",
            credential_helper
            or f"!f() {{ echo username=builder; echo password={self.secret}; }}; f",
        )
        documents = (
            valid_documents(PROFILE)
            if tool_ref is None
            else pinned_documents(tool_ref, PROFILE)
        )
        profiles = pushed(profiles_repo(tmp_path, documents))
        environment = remote_environment(
            tmp_path, self.kit, profiles, kind, self.python, **env
        )
        self.done = container_sh(self.root, "build", environment, shell)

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
    assert build.secret in clone.stdin, (
        "the credential reaches the clone on its standard input"
    )
    assert f"{WORKSPACE_VOLUME}:" in " ".join(clone.argv)
    assert not any(f"{build.root}:" in word for word in clone.argv), (
        "a remote engine cannot read this checkout, so it is not mounted"
    )
    for stub in (build.kit.docker, build.kit.devcontainer, build.kit.code):
        for call in stub.calls():
            assert build.secret not in call.line, (
                f"the credential is in an argument: {call.line}"
            )
    assert build.secret not in build.done.stdout + build.done.stderr


# What may stand before the host of origin and is not a password: a token as the user
# name, which fails at authentication and which the documents say never belongs there. A
# password is refused (`tests/test_origin_password_paths.py`).
USER_INFO = {"token": "{secret}"}


@pytest.mark.parametrize("userinfo", USER_INFO.values(), ids=USER_INFO)
def test_a_secret_in_the_url_of_origin_is_not_printed_and_not_cloned_with(
    tmp_path: Path, userinfo: str
) -> None:
    """One function serves a remote build that pins nothing, so it is held to the pinned
    rule."""
    secret = f"url-secret-{uuid.uuid4().hex}"
    url = ORIGIN.replace("https://", f"https://{userinfo.format(secret=secret)}@")
    build = RemoteBuild(tmp_path, "ssh", origin_url=url)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    assert secret not in build.done.stdout + build.done.stderr
    assert (
        f"cloning {ORIGIN} ({build.branch}) into {WORKSPACE_VOLUME}"
        in build.done.stdout
    )
    (clone,) = [call for call in build.runs() if call.stdin and "clone" in call.stdin]
    assert clone.stdin is not None
    assert f"clone --branch '{build.branch}' '{ORIGIN}' " in clone.stdin
    holding = [line for line in clone.stdin.splitlines() if secret in line]
    assert all(".git-credentials" in line for line in holding)


@pytest.mark.parametrize("userinfo", USER_INFO.values(), ids=USER_INFO)
def test_a_failed_remote_clone_names_origin_with_no_user_info(
    tmp_path: Path, userinfo: str
) -> None:
    secret = f"url-secret-{uuid.uuid4().hex}"
    url = ORIGIN.replace("https://", f"https://{userinfo.format(secret=secret)}@")
    build = RemoteBuild(tmp_path, "ssh", origin_url=url, clone_fails=True)

    assert build.done.returncode != 0
    assert f"Cloning {ORIGIN} into the volume failed" in build.done.stderr, (
        build.done.stderr
    )
    assert f"branch '{build.branch}' is not on origin after all" in build.done.stderr, (
        "a build that pins nothing clones the branch of this checkout, so that is the "
        "cause named"
    )
    assert "tool_ref" not in build.done.stderr
    assert secret not in build.done.stdout + build.done.stderr


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_remote_build_pushes_the_profile_once_the_container_is_up(
    tmp_path: Path, kind: str
) -> None:
    build = RemoteBuild(tmp_path, kind)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    pushes = build.python.calls("profile-push")
    assert len(pushes) == 1, (
        f"expected one push, the build made: {[p.line for p in pushes]}"
    )
    assert pushes[0].value_of("--container") == BUILT_CONTAINER
    assert pushes[0].seen[-1] == "up", "the push is the step after the container is up"


def test_an_ssh_engine_is_given_the_transformed_shell_env_and_no_profile_map(
    tmp_path: Path,
) -> None:
    build = RemoteBuild(tmp_path, "ssh")

    assert build.done.returncode == 0, build.done.stderr[-800:]
    seeds = [call for call in build.runs() if call.stdin == TRANSFORMED]
    assert len(seeds) == 1, (
        "the remote flavor of shell.env is seeded, once, on standard input"
    )
    assert all(not hits_in(call.line) for call in build.kit.docker.calls())
    assert all(not hits_in(call.stdin or "") for call in build.kit.docker.calls()), (
        "no profile map, and nothing else a profile superseded, rides in with it"
    )
    assert build.container_env()["DEVCONTAINER_SSM_PREFIX"] == ""
    assert "DEVCONTAINER_ENGINE_KIND" not in build.container_env()


def test_an_ec2_engine_is_told_its_prefix_and_seeded_nothing_of_shell_env(
    tmp_path: Path,
) -> None:
    build = RemoteBuild(tmp_path, "ec2")

    assert build.done.returncode == 0, build.done.stderr[-800:]
    assert [
        call for call in build.runs() if call.stdin in (SHELL_ENV, TRANSFORMED)
    ] == [], "its container bootstraps shell.env from Parameter Store at postCreate"
    assert build.container_env()["DEVCONTAINER_SSM_PREFIX"] == SSM_PREFIX


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_remote_build_is_one_override_config_with_the_profiles_names(
    tmp_path: Path, kind: str
) -> None:
    build = RemoteBuild(tmp_path, kind)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    override = build.override()
    assert (
        override["workspaceMount"]
        == f"source={WORKSPACE_VOLUME},target=/workspaces,type=volume"
    )
    assert override["updateRemoteUserUID"] is False, (
        "a Linux host's uid must not move the user"
    )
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
    (up,) = [
        call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ]
    assert "--override-config" in up.argv
    assert ("--id-label", f"devcontainer.profile={PROFILE}") in zip(
        up.argv, up.argv[1:], strict=False
    )


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_remote_build_of_a_branch_named_like_a_tag_clones_the_branch_by_its_name(
    tmp_path: Path, kind: str
) -> None:
    """Git writes such a branch as `heads/<name>` wherever it shortens the ref, and
    origin has no branch of that name: the build must ask for the branch, not for the
    shortened spelling."""
    build = RemoteBuild(tmp_path, kind, tag_like_the_branch=True)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    (clone,) = [call for call in build.runs() if call.stdin and "clone" in call.stdin]
    assert clone.stdin is not None
    assert f"clone --branch '{build.branch}' '{ORIGIN}'" in clone.stdin
    assert "heads/" not in build.done.stdout + build.done.stderr


def test_a_remote_build_refuses_a_branch_that_is_not_on_origin(tmp_path: Path) -> None:
    build = RemoteBuild(tmp_path, "ssh", branch_on_origin=False)

    assert build.done.returncode != 0
    assert f"Branch '{build.branch}' does not exist on origin" in build.done.stderr
    assert [line for line in build.kit.docker.lines() if "volume create" in line] == []
    assert build.kit.devcontainer.calls() == [], "it stopped before the CLI was reached"


def test_an_ssh_engine_build_with_no_shell_env_is_refused_before_a_volume_is_created(
    tmp_path: Path,
) -> None:
    build = RemoteBuild(tmp_path, "ssh", shell_env=False)

    assert build.done.returncode != 0
    assert "shell.env" in build.done.stderr, build.done.stderr
    assert engine_changes(build.kit) == [], (
        "the ssh engine seeds the payload it renders from shell.env, so it needs the "
        "file before the clone makes a volume"
    )


def test_an_ec2_engine_build_does_not_need_shell_env(tmp_path: Path) -> None:
    build = RemoteBuild(tmp_path, "ec2", shell_env=False)

    assert build.done.returncode == 0, build.done.stderr[-800:]


def test_an_ssh_engine_whose_payload_cannot_be_seeded_removes_the_volume_it_made(
    tmp_path: Path,
) -> None:
    build = RemoteBuild(tmp_path, "ssh", seed_fails=True)

    assert build.done.returncode != 0
    removed = [
        line for line in engine_changes(build.kit) if line.startswith("volume rm ")
    ]
    assert removed == [f"volume rm {WORKSPACE_VOLUME}"]
    assert f"{WORKSPACE_VOLUME} was removed" in build.done.stdout + build.done.stderr


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_remote_build_refuses_commits_that_are_not_on_origin(
    tmp_path: Path, kind: str
) -> None:
    build = RemoteBuild(tmp_path, kind, unpushed_commit=True)

    assert build.done.returncode != 0
    assert f"1 commit(s) are not on origin/{build.branch}" in build.done.stderr, (
        build.done.stderr
    )
    assert UNPUSHED_SUBJECT in build.done.stderr, (
        "the commits it would leave behind are listed"
    )
    assert f"git push origin {build.branch}" in build.done.stderr
    assert f"make build PROFILE={PROFILE} FORCE=1" in build.done.stderr, (
        "the way past it is named"
    )
    assert engine_changes(build.kit) == [], (
        "it stopped before it made or removed anything"
    )
    assert build.kit.devcontainer.calls() == [], "it stopped before the CLI was reached"


def _listed_commits(stderr: str) -> list[str]:
    """The lines a refusal lists between its sentence about origin and the way to push,
    stripped of their indent."""
    lines = stderr.splitlines()
    first = next(
        n for n, line in enumerate(lines) if "would simply not be in it:" in line
    )
    last = next(n for n, line in enumerate(lines) if "Push them:" in line)
    return [line.strip() for line in lines[first + 1 : last] if line.strip()]


@pytest.mark.parametrize("setting", OUTPUT_SETTINGS.values(), ids=OUTPUT_SETTINGS)
def test_a_signed_commit_not_on_origin_is_one_commit_whatever_git_is_set_to_print(
    tmp_path: Path, setting: tuple[str, str]
) -> None:
    build = RemoteBuild(
        tmp_path,
        "ssh",
        unpushed_commit=True,
        signed_with=signing_key(tmp_path / "keys"),
        output_setting=setting,
    )

    plain_line = rf"[0-9a-f]{{7,64}} {re.escape(UNPUSHED_SUBJECT)}"
    shown = git(build.root, "log", "--oneline", f"origin/{build.branch}..HEAD")
    assert not re.fullmatch(plain_line + "\n", shown), (
        "the setting is not in effect, so this case would pass for any code"
    )
    assert build.done.returncode != 0
    assert f"1 commit(s) are not on origin/{build.branch}" in build.done.stderr, (
        build.done.stderr
    )
    listed = _listed_commits(build.done.stderr)
    assert len(listed) == 1, listed
    assert re.fullmatch(plain_line, listed[0]), repr(listed[0])


def test_a_signing_key_is_refused_when_the_build_makes_no_commit_to_sign(
    tmp_path: Path,
) -> None:
    with pytest.raises(ValueError, match="signed_with.*unpushed_commit"):
        RemoteBuild(tmp_path, "ssh", signed_with=tmp_path / "keys" / "unused-key")


@pytest.mark.parametrize(
    "force", FORCE_VALUES_THAT_ARE_NOT_ONE, ids=["0", "true", "yes", "empty"]
)
def test_no_value_of_force_but_1_builds_without_the_commits_origin_lacks(
    tmp_path: Path, force: str
) -> None:
    build = RemoteBuild(tmp_path, "ssh", unpushed_commit=True, FORCE=force)

    assert build.done.returncode != 0, "FORCE=" + force + " is not FORCE=1"
    assert f"1 commit(s) are not on origin/{build.branch}" in build.done.stderr, (
        build.done.stderr
    )
    assert engine_changes(build.kit) == []


def test_force_1_builds_without_the_commits_origin_lacks(tmp_path: Path) -> None:
    build = RemoteBuild(tmp_path, "ssh", unpushed_commit=True, FORCE="1")

    assert build.done.returncode == 0, build.done.stderr[-800:]
    (clone,) = [call for call in build.runs() if call.stdin and "clone" in call.stdin]
    assert clone.stdin is not None
    assert f"clone --branch '{build.branch}' '{ORIGIN}'" in clone.stdin, (
        "the build is of origin, which is what FORCE=1 accepts"
    )


def test_the_origin_seed_runs_private_then_hands_the_volume_to_the_container_user(
    tmp_path: Path,
) -> None:
    build = RemoteBuild(tmp_path, "ssh", CONTAINER_UID_GID=SEED_UID_GID)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    (clone,) = [call for call in build.runs() if call.stdin and "clone" in call.stdin]
    assert clone.stdin is not None
    lines = clone.stdin.splitlines()
    credential = next(
        n for n, line in enumerate(lines) if "/root/.git-credentials" in line
    )
    cloning = next(n for n, line in enumerate(lines) if " clone " in f" {line} ")
    assert lines[:2] == ["set -e", "umask 077"], (
        "the credential file and the clone are made under a mask that leaves them "
        "private"
    )
    assert credential < cloning, "the credential is written, then the clone reads it"
    assert lines[-1].startswith(f"chown -R {SEED_UID_GID} "), (
        "the last step hands the clone to the container user, so it can write in it: "
        + lines[-1]
    )


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_remote_build_of_a_checkout_with_no_origin_is_refused_before_a_volume_is_made(
    tmp_path: Path, kind: str
) -> None:
    # A checkout with no origin remote has no remote-tracking branch either, so the
    # branch is not on origin and the remedy of that refusal, a push to origin, could
    # not be followed: the refusal that names the missing remote comes first.
    build = RemoteBuild(tmp_path, kind, origin=False, branch_on_origin=False)

    assert build.done.returncode != 0
    assert "This checkout has no origin remote" in build.done.stderr, build.done.stderr
    assert "does not exist on origin" not in build.done.stderr, (
        "there is no origin to push the branch to, so the advice to push it is the "
        "wrong one"
    )
    assert "git remote add origin" in build.done.stderr, "the way to add one is named"
    assert engine_changes(build.kit) == [], (
        "it stopped before it made or removed anything"
    )


# ---------------------------------------------------------------------------
# a profile that pins its tooling is seeded from origin at the ref, on every engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_pinned_remote_build_clones_origin_at_the_ref_and_not_at_the_current_branch(
    tmp_path: Path, kind: str
) -> None:
    build = RemoteBuild(tmp_path, kind, tool_ref=REF)

    assert build.done.returncode == 0, build.done.stderr[-800:]
    (clone,) = [call for call in build.runs() if call.stdin and "clone" in call.stdin]
    assert clone.stdin is not None
    assert f"clone --branch '{REF}' '{ORIGIN}'" in clone.stdin
    assert f"'{build.branch}'" not in clone.stdin, (
        "the branch of this checkout is not cloned"
    )
    assert build.secret in clone.stdin, (
        "the credential reaches the clone on its standard input"
    )
    resolutions = build.python.calls(TOOL_RESOLVE)
    assert len(resolutions) == 1, "the ref was resolved once"
    resolved = resolutions[0]
    assert resolved.value_of("--ref") == REF
    assert resolved.stdin is not None and resolved.stdin.strip() == ORIGIN


@pytest.mark.parametrize(
    ("branch_on_origin", "unpushed_commit"),
    [
        pytest.param(False, False, id="no-branch-on-origin"),
        pytest.param(True, True, id="commits-origin-lacks"),
    ],
)
def test_a_pinned_remote_build_does_not_ask_that_this_checkouts_branch_is_on_origin(
    tmp_path: Path, branch_on_origin: bool, unpushed_commit: bool
) -> None:
    build = RemoteBuild(
        tmp_path,
        "ssh",
        tool_ref=REF,
        branch_on_origin=branch_on_origin,
        unpushed_commit=unpushed_commit,
    )

    assert build.done.returncode == 0, build.done.stderr[-800:]
    assert "does not exist on origin" not in build.done.stderr
    assert "are not on origin" not in build.done.stderr


@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_pinned_remote_build_whose_ref_origin_lacks_exits_1_with_the_resolver_message(
    tmp_path: Path, kind: str
) -> None:
    build = RemoteBuild(tmp_path, kind, tool_ref=REF, refusal=REFUSAL)

    assert build.done.returncode == 1
    assert REFUSAL in build.done.stderr, "the resolver's message is what is printed"
    assert engine_changes(build.kit) == [], "nothing was made or removed"
    assert [line for line in build.kit.docker.lines() if "volume" in line] == []
    assert build.kit.devcontainer.calls() == [], "the devcontainer CLI was not reached"


def test_a_selection_without_the_tool_ref_key_is_refused_before_anything_is_made(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    answer_a_build(kit)
    root = checkout(tmp_path, SHELL_ENV)
    profiles = pushed(profiles_repo(tmp_path, valid_documents(PROFILE)))
    environment = remote_environment(tmp_path, kit, profiles, "ssh")
    del environment["TOOL_REF"]

    done = container_sh(root, "build", environment)

    assert done.returncode != 0
    assert "TOOL_REF is not set" in done.stderr, done.stderr
    assert "make build PROFILE=<name>" in done.stderr, (
        "it says where the selection comes from"
    )
    assert engine_changes(kit) == []
    assert kit.devcontainer.calls() == []


def _git_credentials_under_errexit(
    tmp_path: Path, git_status: int
) -> subprocess.CompletedProcess[str]:
    """`rdc_git_credentials` called by itself, under the options the script runs with.

    A stand-in `git` answers `credential fill` with `git_status`, and with a credential
    when that is 0. The function is called as a plain command, where a failing step ends
    the script, and then in the command substitution `container.sh` reads it through.
    """
    body = _function_body(
        "rdc_git_credentials", _CONTAINER_SH.read_text(encoding="utf-8")
    )
    stand_in = tmp_path / "bin" / "git"
    stand_in.parent.mkdir()
    stand_in.write_text(
        "#!/bin/sh\n"
        "cat > /dev/null\n"
        f"if [ {git_status} -ne 0 ]; then echo 'fatal: no credential' >&2; exit "
        f"{git_status}; fi\n"
        "printf 'username=builder\\npassword=secret\\n'\n",
        encoding="utf-8",
    )
    stand_in.chmod(0o755)
    script = (
        "set -euo pipefail\n"
        f"rdc_git_credentials() {{\n{body}\n}}\n"
        "rdc_git_credentials https://git.example.invalid/team/repo.git > /dev/null\n"
        'echo "direct call returned"\n'
        'echo "substitution: [$(rdc_git_credentials https://git.example.invalid/x)]"\n'
    )
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={
            "PATH": f"{stand_in.parent}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path),
        },
        timeout=command_timeout(),
    )


def test_a_git_that_holds_no_credential_is_an_empty_answer_and_does_not_end_the_script(
    tmp_path: Path,
) -> None:
    done = _git_credentials_under_errexit(tmp_path, git_status=128)

    assert done.returncode == 0, done.stderr
    assert "direct call returned" in done.stdout, "an empty answer is not a failure"
    assert "substitution: []" in done.stdout


def test_a_git_that_holds_a_credential_gives_its_user_then_its_secret(
    tmp_path: Path,
) -> None:
    done = _git_credentials_under_errexit(tmp_path, git_status=0)

    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == [
        "direct call returned",
        "substitution: [builder",
        "secret]",
    ]
