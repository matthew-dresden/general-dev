"""`make exec` opens a shell in the container; `make shell` reports its removal.

The cutover deleted the SSH transport, and with it the host-shell script and
any interactive path to the EC2 host. That is deliberate: the remote engine is now
reached over an SSM port forward carrying the docker API only, and the host has
no human access path by design.

Two things follow, and this module pins both.

`make exec` is the replacement people actually need -- a shell inside the
container, on whichever engine the active context points at. The shell itself
is an input (`CONTAINER_SHELL`), not a literal, so an image shipping something
other than zsh needs no edit.

`make shell` is kept as a notice that exits non-zero rather than deleted
outright. An operator with the old command in muscle memory, or a script still
calling it, gets a specific explanation and a pointer to `make exec` instead of
make's bare "No rule to make target", which says nothing about why. It is
declared in `tests/data/help-unadvertised.txt` so `make help` does not offer a
capability that no longer exists.

The notice is asserted by running it in a real subprocess, bounded by a
configurable timeout per the no-hardcoded-timeouts rule, because its whole value
is the behaviour a caller observes. Everything else is asserted against source.
"""

from __future__ import annotations

import os
import pty
import re
import subprocess
from pathlib import Path

import pytest
from build_support import LOCAL_CONTEXT, PROFILE, Build, command_status
from devcontainer_config.hostprobe import read_positive_seconds
from docker_stub import command_timeout

_REPO_ROOT = Path(__file__).resolve().parent.parent
_MAKEFILE = _REPO_ROOT / "Makefile"
_CONTAINER_SH = _REPO_ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_CONFIG_ENV = _REPO_ROOT / ".devcontainer" / "remote-docker" / "config.env"
_UNADVERTISED = _REPO_ROOT / "tests" / "data" / "help-unadvertised.txt"

CONTAINER = "cid123"

# The labels a container of the project, and of one profile, carries: what the target
# selects the container by.
_PROJECT_FILTER = "label=devcontainer.project=general-dev"
_PROFILE_FILTER_PREFIX = "label=devcontainer.profile="

_TIMEOUT_ENV_VAR = "MAKE_SHELL_NOTICE_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0


def _makefile_text() -> str:
    return _MAKEFILE.read_text(encoding="utf-8")


def _recipe(target: str) -> str:
    text = _makefile_text()
    match = re.search(rf"^{re.escape(target)}:.*?\n((?:\t.*\n)+)", text, re.MULTILINE)
    assert match is not None, f"no recipe found for target {target!r}"
    return match.group(1)


def test_make_shell_reports_its_removal_and_exits_non_zero() -> None:
    """The observable behaviour, run for real: a specific message, not make's
    default."""
    result = subprocess.run(
        ["make", "shell"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert result.returncode != 0, "make shell must fail; the capability is gone"
    combined = result.stdout + result.stderr
    assert "No rule to make target" not in combined, (
        "the target must exist and explain itself, not fall through to make's default "
        "error"
    )
    assert "make exec" in combined, "the notice must point at the replacement"
    for token in ("SSH", "SSM"):
        assert token in combined, (
            f"the notice should say why: expected {token!r} in the message"
        )


@pytest.mark.parametrize("target", ["exec", "shell"])
def test_target_is_declared_phony(target: str) -> None:
    phony = re.search(
        r"^\.PHONY:(.*?)(?<!\\)\n", _makefile_text(), re.MULTILINE | re.DOTALL
    )
    assert phony is not None, "no .PHONY declaration found"
    assert target in phony.group(1).split(), (
        f"{target} must be .PHONY; it produces no file"
    )


def test_exec_target_delegates_to_container_sh() -> None:
    assert "$(call CONTAINER_FOR_PROFILE,exec," in _recipe("exec"), (
        "make exec must delegate to container.sh rather than duplicating docker exec "
        "logic"
    )


def test_container_sh_dispatches_exec_to_a_distinct_helper() -> None:
    """`exec` dispatches to rdc_exec_shell, not the non-interactive rdc_exec_probe
    helper.

    rdc_exec_probe is what the verify and seed steps use to run one command and
    capture its output. Reusing that name would have silently replaced it, so the
    interactive shell has its own.
    """
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    assert "rdc_exec_shell()" in text
    assert re.search(
        r"^\s*exec\)\s+rdc_require_docker && rdc_exec_shell ;;", text, re.MULTILINE
    ), "the exec case must dispatch to rdc_exec_shell"
    assert re.search(r"^rdc_exec_probe\(\) \{", text, re.MULTILINE), (
        "the non-interactive helper must survive; the verify and seed steps depend on "
        "it"
    )
    assert not re.search(r"^rdc_exec\(\) \{", text, re.MULTILINE), (
        "rdc_exec had one caller, the unpushed-work check, which now runs the guard "
        "instead"
    )


def test_the_shell_is_an_input_not_a_literal() -> None:
    """CONTAINER_SHELL is configurable, per the input-driven configuration rule."""
    config = _CONFIG_ENV.read_text(encoding="utf-8")
    assert re.search(r'^: "\$\{CONTAINER_SHELL:=', config, re.MULTILINE), (
        "CONTAINER_SHELL must be declared in config.env's overridable form"
    )
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    body = re.search(r"rdc_exec_shell\(\) \{(.*?)\n\}", text, re.DOTALL)
    assert body is not None
    assert "$CONTAINER_SHELL" in body.group(1), (
        "rdc_exec_shell must honour CONTAINER_SHELL"
    )
    assert "/bin/zsh" not in body.group(1), (
        "the shell must not be hardcoded in the function body"
    )


def test_exec_is_advertised_and_shell_is_declared_unadvertised() -> None:
    """help offers the replacement and does not offer the removed capability."""
    text = _makefile_text()
    assert '"make exec"' in text, "make exec must appear in the help output"
    declarations = _UNADVERTISED.read_text(encoding="utf-8")
    match = re.search(r"^shell:\s*(\S.*)$", declarations, re.MULTILINE)
    assert match is not None, "shell must be declared in help-unadvertised.txt"
    assert match.group(1).strip(), "the declaration must carry a non-empty reason"


def test_no_recipe_reintroduces_a_host_shell_path() -> None:
    """Neither target may reach the host: that path was closed at cutover.

    The check is against invocations, not against the word. The `shell` notice
    legitimately says "SSH" and "SSM" in its explanatory text -- that prose is
    the whole point of keeping the target -- so lines that only print are
    excluded and the executable remainder is what gets asserted.
    """
    for target in ("exec", "shell"):
        commands = [
            line
            for line in _recipe(target).splitlines()
            if line.strip() and "printf" not in line
        ]
        remainder = "\n".join(commands)
        assert not re.search(r"(^|[\s;|&])ssh\b", remainder), (
            f"{target} must not invoke ssh; the host has no interactive path"
        )
        assert "start-session" not in remainder, (
            f"{target} must not open an SSM session to the host; the container is the "
            "boundary"
        )


def test_the_shell_notice_explains_itself_in_prose() -> None:
    """The exclusion above must not let the notice lose its explanation.

    Excluding printf lines from the invocation check would also hide the notice
    going silent, so the prose is asserted separately and directly.
    """
    printed = [line for line in _recipe("shell").splitlines() if "printf" in line]
    assert printed, "the shell notice must print something"
    text = "\n".join(printed)
    assert "SSH" in text and "SSM" in text, "the notice must say what replaced what"
    assert "make exec" in text, "the notice must point at the replacement"


# ---------------------------------------------------------------------------
# the shell is opened as the container user, never as the image's own
# ---------------------------------------------------------------------------


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _in_a_terminal(
    build: Build, target: str = "exec", **env: str
) -> subprocess.CompletedProcess[str]:
    """`make <target> PROFILE=<profile>` over the checkout with a terminal as standard
    input.

    The slave end of a pseudo-terminal is the process's standard input, so `[ -t 0 ]`
    holds in it as it does in a person's session. Standard output and error are pipes,
    which is how every other case in this module reads them.
    """
    argv, environment = build.invocation(target, env=env)
    master, slave = pty.openpty()
    try:
        return subprocess.run(
            argv,
            stdin=slave,
            capture_output=True,
            text=True,
            env=environment,
            cwd=build.root,
            check=False,
            timeout=command_timeout(),
        )
    finally:
        os.close(slave)
        os.close(master)


def _message_lines(stderr: str) -> list[str]:
    """What the script said on standard error, one entry for each non-empty line,
    without the escape sequences and without the line make adds when a recipe fails."""
    return [
        _ANSI.sub("", line)
        for line in stderr.splitlines()
        if line.strip() and not line.startswith("make:")
    ]


def test_exec_without_a_terminal_says_so_in_one_line_and_starts_no_shell(
    tmp_path: Path,
) -> None:
    """The cause is that standard input is not a terminal, and the one line says so and
    names both ways on, instead of blaming the shell and naming another one."""
    build = Build(tmp_path)
    build.kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")

    done = build.make("exec")

    assert command_status(done) == 1, done.stderr[-600:]
    (message,) = _message_lines(done.stderr)
    assert "standard input is not a terminal" in message
    assert "run it from a terminal" in message
    assert f"make exec PROFILE={PROFILE} CMD='<command>'" in message
    assert "could not be started" not in done.stderr
    assert "CONTAINER_SHELL" not in done.stderr
    assert [
        call for call in build.kit.docker.calls() if call.argv[:1] == ("exec",)
    ] == [], "no shell is started when there is no terminal to give it"


def test_a_shell_that_cannot_start_in_a_terminal_still_gets_the_shell_banner(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")
    build.kit.docker.answer(
        "exec", returncode=126, stderr="OCI runtime exec failed: no such file\n"
    )

    done = _in_a_terminal(build, CONTAINER_SHELL="/usr/bin/absent-shell")

    assert command_status(done) == 1, done.stderr[-600:]
    heading, _rule, *body = _message_lines(done.stderr)[-5:]
    assert heading == (
        "  The shell '/usr/bin/absent-shell' could not be started in the container"
    )
    assert body == [
        "  The container is running; the shell itself failed to start.",
        "  If the image does not ship that shell, name one it does have:",
        f"    CONTAINER_SHELL=/bin/bash make exec PROFILE={PROFILE}",
    ]
    assert "not a terminal" not in done.stderr


def test_exec_finds_its_container_by_the_project_and_profile_labels(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")

    done = _in_a_terminal(build)

    assert done.returncode == 0, done.stderr[-600:]
    first_ps = [call for call in build.kit.docker.calls() if "ps" in call.argv][0]
    assert first_ps.argv == (
        "--context",
        LOCAL_CONTEXT,
        "ps",
        "-aq",
        "--filter",
        _PROJECT_FILTER,
        "--filter",
        f"{_PROFILE_FILTER_PREFIX}{PROFILE}",
    )


def test_exec_opens_the_shell_as_the_container_user(tmp_path: Path) -> None:
    """The base image's default user is root, and a root shell writes root-owned files
    into the volumes the container user owns, so the shell is opened as the user every
    other call uses."""
    build = Build(tmp_path)
    build.kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")

    done = _in_a_terminal(
        build, CONTAINER_SHELL="/usr/bin/the-shell", CONTAINER_USER="the-user"
    )

    assert done.returncode == 0, done.stderr[-600:]
    (opened,) = [
        call for call in build.kit.docker.calls() if call.argv[:1] == ("exec",)
    ]
    assert opened.argv == (
        "exec",
        "-it",
        "-u",
        "the-user",
        CONTAINER,
        "/usr/bin/the-shell",
    )


def test_exec_runs_as_vscode_unless_told_otherwise(tmp_path: Path) -> None:
    build = Build(tmp_path)
    build.kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")

    done = _in_a_terminal(build)

    assert done.returncode == 0, done.stderr[-600:]
    (opened,) = [
        call for call in build.kit.docker.calls() if call.argv[:1] == ("exec",)
    ]
    assert opened.argv[:5] == ("exec", "-it", "-u", "vscode", CONTAINER)


def test_every_docker_exec_of_container_sh_names_the_user_it_runs_as() -> None:
    """No call reaches into the container as whoever the image makes the default."""
    calls = [
        (number, line.strip())
        for number, line in enumerate(
            _CONTAINER_SH.read_text(encoding="utf-8").splitlines(), 1
        )
        if re.search(r"\bdocker exec\b", line) and not line.lstrip().startswith("#")
    ]
    assert calls, "container.sh runs commands in the container through docker exec"
    without = [
        (number, line) for number, line in calls if '-u "$CONTAINER_USER"' not in line
    ]
    assert without == [], f"docker exec without -u in container.sh: {without}"
