"""`push-secrets.sh` on an ssh engine writes into the project's running containers, by
profile.

An ssh engine has no store behind it, so `make push-secrets` writes the configuration
payload into the container itself. Containers used to be told apart by a variable the
operator gave, named for the container, and a second running container of the project
was a refusal that asked for it. Several profiles now keep a container each on one
engine, all labeled with the one pinned project name, and the payload is the same for
every one of them: the engine's `shell.env` is not a profile's. So the script writes it
into every running container of the project, and `PROFILE`, when it is set, narrows the
set to the one container that profile owns. A container is selected by its labels and by
nothing else.

The cases run the real script against the stand-in resolver (an ssh engine) and the
stand-ins in `tests/docker_stub.py`, which capture what each `exec -i` was given on its
standard input.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from pathlib import Path

from docker_stub import StubKit, run
from superseded_terms import assigned_variable

_ROOT = Path(__file__).resolve().parents[1]
_PUSH_SECRETS_SH = _ROOT / ".devcontainer" / "remote-docker" / "push-secrets.sh"

PROJECT_LABEL = "label=devcontainer.project=general-dev"
PROFILE_LABEL_PREFIX = "label=devcontainer.profile="
WORKSPACE = "/workspaces/general-dev"
# The docker context the stand-in resolver prints for the engine; every call of the
# script names it ahead of the verb.
ENGINE_CONTEXT = "fake-engine-context"


def _resolver_bin(tmp_path: Path) -> Path:
    """A directory whose python3 answers `resolve-instance` with an ssh engine and runs
    the rest."""
    real_python = shutil.which("python3")
    assert real_python is not None, "python3 must be installed to run this suite"
    certs = tmp_path / "certs"
    certs.mkdir()
    block = (
        "INSTANCE=fake-engine\n"
        "KIND=ssh\n"
        f"DOCKER_CONTEXT={ENGINE_CONTEXT}\n"
        f"CERTS_DIR={certs}\n"
        "ENGINE_HOST=engine.example.invalid\n"
        "ENGINE_PORT=22022\n"
        "ENGINE_USER=engineer\n"
        "ENGINE_DOCKER_ADDR=/var/run/docker.sock\n"
        "ENGINE_ENDPOINT=ssh://engineer@engine.example.invalid:22022\n"
    )
    bin_dir = tmp_path / "resolver-bin"
    bin_dir.mkdir()
    fake = bin_dir / "python3"
    fake.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = "-m" ] && [ "$2" = "devcontainer_config.cli" ]'
        ' && [ "$3" = "resolve-instance" ]; then\n'
        "  cat <<'RD_TEST_BLOCK'\n"
        f"{block}"
        "RD_TEST_BLOCK\n"
        "  exit 0\n"
        "fi\n"
        f'exec "{real_python}" "$@"\n',
        encoding="utf-8",
    )
    fake.chmod(0o755)
    return bin_dir


def _push(
    tmp_path: Path, kit: StubKit, **env: str
) -> tuple[subprocess.CompletedProcess[str], str]:
    """`push-secrets.sh` on the ssh engine; the process, and the `shell.env` marker it
    was given."""
    marker = f"marker-{uuid.uuid4().hex}"
    (tmp_path / "shell.env").write_text(
        f"export CASE_MARKER='{marker}'\n", encoding="utf-8"
    )
    path = os.pathsep.join(
        [str(kit.bin_dir), str(_resolver_bin(tmp_path)), os.environ["PATH"]]
    )
    environment = kit.environment(
        PATH=path,
        SHELL_ENV_SOURCE=str(tmp_path / "shell.env"),
        REPO_SHELL_ENV=str(tmp_path / "shell.env"),
        **env,
    )
    return run(["bash", str(_PUSH_SECRETS_SH)], environment, cwd=_ROOT), marker


def _engine_calls(kit: StubKit) -> list[tuple[str, ...]]:
    """Each docker call of the run as its verb and arguments.

    Every call names the engine the resolver printed ahead of the verb, so none of them
    depends on the machine's active context. A call that does not fails here, instead of
    being passed over by a filter on its verb.
    """
    pin = ("--context", ENGINE_CONTEXT)
    calls = [call.argv for call in kit.docker.calls()]
    unpinned = [argv for argv in calls if argv[:2] != pin]
    assert not unpinned, f"calls that do not name the engine: {unpinned}"
    return [argv[len(pin) :] for argv in calls]


def _ps_calls(kit: StubKit) -> list[tuple[str, ...]]:
    return [argv for argv in _engine_calls(kit) if argv[:1] == ("ps",)]


def _exec_calls(kit: StubKit) -> list[tuple[str, ...]]:
    return [argv for argv in _engine_calls(kit) if argv[:1] == ("exec",)]


def test_every_running_container_of_the_project_receives_the_payload(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", "-aq", stdout="id-alpha\nid-beta\n")

    done, marker = _push(tmp_path, kit)

    assert done.returncode == 0, done.stderr
    (query,) = _ps_calls(kit)
    assert query[query.index("--filter") + 1] == PROJECT_LABEL
    assert "status=running" in query
    assert not any(token.startswith(PROFILE_LABEL_PREFIX) for token in query)
    executed = _exec_calls(kit)
    assert len(executed) == 4, "one write and one check for each of the two containers"
    for position, ident in enumerate(("id-alpha", "id-beta")):
        writes = executed[position * 2 : position * 2 + 2]
        assert all(ident in argv for argv in writes), (ident, writes)
    delivered = [call.stdin for call in kit.docker.calls() if call.stdin is not None]
    shell_envs = [text for text in delivered if marker in text]
    assert len(shell_envs) == 2, "each container was given the same shell.env on stdin"
    assert any(f"cat > '{WORKSPACE}/shell.env'" in " ".join(argv) for argv in executed)
    assert marker not in " ".join(" ".join(argv) for argv in executed), "never in argv"


def test_a_profile_narrows_the_receiver_to_the_container_it_owns(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", "-aq", stdout="id-alpha\n")

    done, _marker = _push(tmp_path, kit, PROFILE="alpha")

    assert done.returncode == 0, done.stderr
    (query,) = _ps_calls(kit)
    assert f"{PROFILE_LABEL_PREFIX}alpha" in query
    assert PROJECT_LABEL in query
    assert len(_exec_calls(kit)) == 2


def test_a_project_with_no_running_container_is_refused_before_anything_is_written(
    tmp_path: Path,
) -> None:
    kit = StubKit(tmp_path)

    done, _marker = _push(tmp_path, kit)

    assert done.returncode != 0
    assert "No running container for project 'general-dev'" in done.stderr
    assert "PROFILE=<name>" in done.stderr, "the remedy is the profile-qualified build"
    assert _exec_calls(kit) == []


def test_container_is_not_a_way_to_select_a_receiver(tmp_path: Path) -> None:
    """A variable of that name selects nothing: the receivers are the ones the labels
    name."""
    kit = StubKit(tmp_path)
    kit.docker.answer("ps", "-aq", stdout="id-alpha\n")

    selector = assigned_variable("container-selector")

    done, _marker = _push(tmp_path, kit, **{selector: "some-other-container"})

    assert done.returncode == 0, done.stderr
    asked = _engine_calls(kit)
    assert asked, "the run reached docker, so the two checks below read something"
    assert [argv for argv in asked if argv[:1] == ("inspect",)] == []
    assert all("some-other-container" not in argv for argv in asked)
