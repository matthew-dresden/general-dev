"""`make exec` opens a shell in the container; `make shell` reports its removal.

The cutover deleted the SSH transport, and with it the host-shell script and
any interactive path to the EC2 host. That is deliberate: the remote engine is now
reached over an SSM port forward carrying the docker API only, and the host has
no human access path by design.

Two things follow, and this module pins both.

`make exec` is the replacement people actually need -- a shell inside the
container, on whichever engine the active context points at. The shell itself
is an input (`CONTAINER_SHELL`), not a literal, so an image shipping something
other than zsh needs no edit. A shell needs a terminal, so without one the target
says so in one line instead of blaming the shell, and `CMD='<command line>'` on
the make command line runs one command with no terminal instead: the string reaches
the container's shell as one argument, standard input is passed through, and the
status the command exits with is the one make prints as `Error N`.

`make shell` is kept as a notice that exits non-zero rather than deleted
outright. An operator with the old command in muscle memory, or a script still
calling it, gets a specific explanation and a pointer to `make exec` instead of
make's bare "No rule to make target", which says nothing about why. It is
declared in `tests/data/help-unadvertised.txt` so `make help` does not offer a
capability that no longer exists.

The notice and both forms of `make exec` are asserted by running them in real
subprocesses, bounded by a configurable timeout per the no-hardcoded-timeouts
rule, with the stand-in `docker` of `tests/docker_stub.py` recording what it was
asked, because their whole value is the behaviour a caller observes. The rest is
asserted against source.
"""

from __future__ import annotations

import os
import pty
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from build_support import LOCAL_CONTEXT, PROFILE, Build, command_status
from devcontainer_config.hostprobe import read_positive_seconds
from docker_stub import Call, command_timeout, run
from gd_kit.executables import resolve_executable
from markdown_blocks import collapse

_REPO_ROOT = Path(__file__).resolve().parent.parent
_MAKEFILE = _REPO_ROOT / "Makefile"
_DEVCONTAINER_DOC = _REPO_ROOT / "docs" / "devcontainer.md"
_EXEC_SECTION = "A shell or one command in the container"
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
        [resolve_executable("make"), "shell"],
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
    """`exec` dispatches to rdc_exec_in_container, which opens a shell with
    rdc_exec_shell or runs a command line with rdc_exec_command, and never to the
    non-interactive rdc_exec_probe helper.

    rdc_exec_probe is what the verify and seed steps use to run one command and
    capture its output. Reusing that name would have silently replaced it, so the
    interactive shell has its own.
    """
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    for function in ("rdc_exec_in_container", "rdc_exec_shell", "rdc_exec_command"):
        assert f"{function}()" in text
    assert re.search(
        r"^\s*exec\)\s+rdc_require_docker && rdc_exec_in_container ;;",
        text,
        re.MULTILINE,
    ), "the exec case must dispatch to rdc_exec_in_container"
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
    for function in ("rdc_exec_shell", "rdc_exec_command"):
        body = re.search(rf"{function}\(\) \{{(.*?)\n\}}", text, re.DOTALL)
        assert body is not None
        assert "$CONTAINER_SHELL" in body.group(1), (
            f"{function} must honour CONTAINER_SHELL"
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


def _run_in_a_terminal(
    argv: Sequence[str], environment: Mapping[str, str], cwd: Path
) -> subprocess.CompletedProcess[str]:
    """`argv` with a terminal as standard input.

    The slave end of a pseudo-terminal is the process's standard input, so `[ -t 0 ]`
    holds in it as it does in a person's session. Standard output and error are pipes,
    which is how every other case in this module reads them.
    """
    master, slave = pty.openpty()
    try:
        return subprocess.run(
            list(argv),
            stdin=slave,
            capture_output=True,
            text=True,
            env=dict(environment),
            cwd=cwd,
            check=False,
            timeout=command_timeout(),
        )
    finally:
        os.close(slave)
        os.close(master)


def _in_a_terminal(
    build: Build, *, profile: str = PROFILE, **env: str
) -> subprocess.CompletedProcess[str]:
    """`make exec PROFILE=<profile>` over the checkout, in a terminal."""
    argv, environment = build.invocation("exec", profile, env=env)
    return _run_in_a_terminal(argv, environment, build.root)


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


@pytest.mark.parametrize("form", ["a shell", "a command"])
def test_exec_finds_its_container_by_the_project_and_profile_labels(
    tmp_path: Path, form: str
) -> None:
    """With two profiles set up, the one named is the one looked for: the labels are
    the selection, in both forms of the target."""
    build = Build(tmp_path, "alpha", "beta")
    build.kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")

    if form == "a shell":
        done = _in_a_terminal(build, profile="beta")
    else:
        done = _with_command(build, "id -un", profile="beta")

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
        f"{_PROFILE_FILTER_PREFIX}beta",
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


# ---------------------------------------------------------------------------
# the command form: one command line, run by the container's shell, no terminal
# ---------------------------------------------------------------------------


def _exec_call(build: Build) -> Call:
    """The one `docker exec` the run made."""
    opened = [call for call in build.kit.docker.calls() if call.argv[:1] == ("exec",)]
    assert len(opened) == 1, f"the run made {len(opened)} docker exec calls"
    return opened[0]


def _with_command(
    build: Build,
    command: str,
    *,
    stdin: str | None = None,
    env: Mapping[str, str] | None = None,
    profile: str = PROFILE,
) -> subprocess.CompletedProcess[str]:
    """`make exec PROFILE=<profile> CMD=<command>` over the checkout, the command given
    as one word of the make command line and standard input closed unless `stdin`."""
    argv, environment = build.invocation("exec", profile, env=env)
    return run(argv + [f"CMD={command}"], environment, cwd=build.root, stdin=stdin)


def _a_running_container(tmp_path: Path) -> Build:
    build = Build(tmp_path)
    build.kit.docker.answer("ps", "-aq", stdout=f"{CONTAINER}\n")
    return build


def test_cmd_is_one_argument_to_the_container_shell_as_the_container_user(
    tmp_path: Path,
) -> None:
    build = _a_running_container(tmp_path)

    done = _with_command(
        build,
        "echo one  two",
        env={"CONTAINER_SHELL": "/usr/bin/the-shell", "CONTAINER_USER": "the-user"},
    )

    assert done.returncode == 0, done.stderr[-600:]
    assert _exec_call(build).argv == (
        "exec",
        "-i",
        "-u",
        "the-user",
        CONTAINER,
        "/usr/bin/the-shell",
        "-lc",
        "--",
        "echo one  two",
    )


def test_cmd_runs_as_vscode_in_the_container_of_the_profile(tmp_path: Path) -> None:
    build = _a_running_container(tmp_path)

    done = _with_command(build, "id -un")

    assert done.returncode == 0, done.stderr[-600:]
    assert _exec_call(build).argv[:5] == ("exec", "-i", "-u", "vscode", CONTAINER)


# What the shell inside the container is to be given, and what a real shell prints for
# it. Each string is one a layer between the person and that shell could change: make
# reads `$`, `#` and `%`, the host shell reads quotes, `;`, `&&`, backticks and a glob,
# and an option parser reads a leading dash.
_AS_TYPED = [
    pytest.param("printf '%s|' one 'two  words'", "one|two  words|", id="spaces"),
    pytest.param("printf '%s' \"it's\" 'say \"hi\"'", 'it\'ssay "hi"', id="quotes"),
    pytest.param(
        "printf '%s' \"$GD_EXEC_PROBE\"", "from-the-inner-shell", id="variable"
    ),
    pytest.param("printf '%s' \"$(printf nested)\"", "nested", id="substitution"),
    pytest.param("printf '%s' `printf ticked`", "ticked", id="backticks"),
    pytest.param("printf a; printf b", "ab", id="semicolon"),
    pytest.param("printf a && printf b", "ab", id="and"),
    pytest.param("printf '%s|' *", "alpha|beta|", id="glob"),
    pytest.param(
        "-no-such-command 2>/dev/null; printf dash", "dash", id="leading-dash"
    ),
    pytest.param("printf '%s' 'back\\slash'", "back\\slash", id="backslash"),
    pytest.param("printf a\nprintf b", "ab", id="newline"),
    pytest.param("printf '%s' '$$'", "$$", id="double-dollar"),
    pytest.param("printf a # not a make comment", "a", id="hash"),
    pytest.param("printf '%s=%d' name 7", "name=7", id="percent-and-equals"),
]


@pytest.mark.parametrize(("command", "printed"), _AS_TYPED)
def test_cmd_reaches_the_container_shell_byte_for_byte(
    tmp_path: Path, command: str, printed: str
) -> None:
    """The recorded argument is the string as typed, so no layer split or read it, and
    the recorded arguments, run by a real shell, print what the string says.

    The shell is run without its `l`, so that no login file of this machine takes part,
    and `HOME` and `ZDOTDIR` name an empty folder, because zsh reads `.zshenv` from the
    folder `ZDOTDIR` names, and from `/etc/zshenv`, in every invocation. What is read is
    the `-c` and what follows it, which holds the `--` that keeps a string that starts
    with a dash from being read as an option.
    """
    build = _a_running_container(tmp_path)
    here = tmp_path / "files"
    here.mkdir()
    for name in ("alpha", "beta"):
        (here / name).write_text(name, encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()

    done = _with_command(build, command)

    assert done.returncode == 0, done.stderr[-600:]
    given = _exec_call(build).argv
    assert given[-3:] == ("-lc", "--", command)
    for name in ("sh", "zsh"):
        shell = shutil.which(name)
        assert shell is not None, f"{name} must be installed to run this suite"
        ran = subprocess.run(
            [shell, "-c", *given[-2:]],
            capture_output=True,
            text=True,
            cwd=here,
            env={
                "PATH": os.environ["PATH"],
                "GD_EXEC_PROBE": "from-the-inner-shell",
                "HOME": str(home),
                "ZDOTDIR": str(home),
            },
            check=False,
            timeout=command_timeout(),
        )
        assert ran.stdout == printed, f"{name}: {ran.stderr}"


def test_cmd_allocates_no_terminal_and_keeps_standard_input_open(
    tmp_path: Path,
) -> None:
    build = _a_running_container(tmp_path)

    _with_command(build, "cat")

    flags = _exec_call(build).argv[1 : _exec_call(build).argv.index(CONTAINER)]
    assert "-i" in flags
    assert not {"-t", "-it", "-ti", "--tty"} & set(flags)


def test_cmd_passes_standard_input_through_to_the_command(tmp_path: Path) -> None:
    build = _a_running_container(tmp_path)
    payload = "first line\nsecond line, no end"

    done = _with_command(build, "cat", stdin=payload)

    assert done.returncode == 0, done.stderr[-600:]
    assert _exec_call(build).stdin == payload


def test_cmd_given_on_the_command_line_is_used_over_the_environment(
    tmp_path: Path,
) -> None:
    build = _a_running_container(tmp_path)

    done = _with_command(build, "echo given", env={"CMD": "echo ambient"})

    assert done.returncode == 0, done.stderr[-600:]
    assert _exec_call(build).argv[-1] == "echo given"


@pytest.mark.parametrize("name", ["CMD", "RDC_EXEC_COMMAND"])
def test_cmd_only_in_the_environment_is_ignored_and_the_shell_is_opened(
    tmp_path: Path, name: str
) -> None:
    """A CI job that exports `CMD` for its own reasons must not turn the interactive
    target into a command run."""
    build = _a_running_container(tmp_path)

    done = _in_a_terminal(build, **{name: "echo ambient"})

    assert done.returncode == 0, done.stderr[-600:]
    assert _exec_call(build).argv[:5] == ("exec", "-it", "-u", "vscode", CONTAINER)
    assert "-lc" not in _exec_call(build).argv


def test_the_exec_recipe_never_puts_cmd_in_a_shell_line() -> None:
    """The string travels in the environment of the recipe. Written into the recipe, it
    would be read again by the shell make starts."""
    assert "CMD" not in _recipe("exec")


# Each string holds something that make acts on when it reads it: a function that runs a
# command or prints, one that stops make, a reference of `CMD` to itself, and a rule
# defined while a recipe is being started. Make reads every variable of its command line
# to put it into the environment of a recipe, so unless `CMD` is left out of that
# environment, the text is read on this machine before any container is looked for.
# `EFFECT` stands for the path of a file that only a run on this machine would create.
_MAKE_FUNCTIONS = [
    pytest.param("echo $(shell touch EFFECT)", id="shell"),
    pytest.param("echo $(call shell,touch EFFECT)", id="call"),
    pytest.param("echo $(foreach word,a b,$(shell touch EFFECT))", id="foreach"),
    pytest.param("echo $(eval $(shell touch EFFECT))", id="eval-shell"),
    pytest.param("echo $(eval $(info HOSTX))", id="eval-info"),
    pytest.param("echo $(eval HOSTX=1)", id="eval-assignment"),
    pytest.param("echo $(eval exec: ; @touch EFFECT)", id="eval-rule"),
    pytest.param("echo $(CMD)", id="self-reference"),
    pytest.param("echo $(info HOSTX)", id="info"),
    pytest.param("echo $(warning HOSTX)", id="warning"),
    pytest.param("echo $(error HOSTX)", id="error"),
]


@pytest.mark.parametrize("command", _MAKE_FUNCTIONS)
def test_make_does_not_read_cmd_on_this_machine(tmp_path: Path, command: str) -> None:
    """The text of `CMD` is for the container's shell alone: no function in it runs,
    prints or stops make here, and it arrives as it was typed."""
    build = _a_running_container(tmp_path)
    effect = tmp_path / "made-by-make-on-the-host"
    typed = command.replace("EFFECT", str(effect))

    done = _with_command(build, typed)

    assert not effect.exists(), "make ran the text of CMD on this machine"
    assert (done.stdout, done.stderr) == ("", ""), "make printed for the text of CMD"
    assert done.returncode == 0, "make stopped for the text of CMD"
    assert _exec_call(build).argv[-1] == typed


def test_cmd_in_the_flags_of_a_parent_make_is_the_command_line(tmp_path: Path) -> None:
    """A `make` that runs this one hands its command line down in `MAKEFLAGS`, with
    each space written after a backslash. What it holds counts as given on the command
    line, as `CMD=` typed here does."""
    build = _a_running_container(tmp_path)

    argv, environment = build.invocation(
        "exec", env={"MAKEFLAGS": r"CMD=echo\ from\ the\ parent"}
    )

    done = run(argv, environment, cwd=build.root)

    assert done.returncode == 0, done.stderr[-600:]
    assert _exec_call(build).argv[-1] == "echo from the parent"


def test_leading_white_space_of_cmd_is_not_kept_and_trailing_white_space_is(
    tmp_path: Path,
) -> None:
    """Make drops the spaces and tabs in front of the value of a variable of its command
    line, and keeps the ones behind it."""
    build = _a_running_container(tmp_path)

    done = _with_command(build, "\t  echo tab  ")

    assert done.returncode == 0, done.stderr[-600:]
    assert _exec_call(build).argv[-1] == "echo tab  "


@pytest.mark.parametrize("given", ["in the environment", "on the command line"])
def test_no_recipe_of_the_makefile_is_started_with_cmd_in_its_environment(
    tmp_path: Path, given: str
) -> None:
    """`unexport CMD` is global: the recipe of any target, not only `exec`, is started
    without a `CMD`, whether it was only in the environment of make or on its command
    line. The recipe is one that a second makefile adds to the repository's, which
    prints what it finds of `CMD`."""
    build = _a_running_container(tmp_path)
    extra = tmp_path / "show-cmd.mk"
    extra.write_text("show-cmd:\n\t@printf '%s' \"[$$CMD]\"\n", encoding="utf-8")
    in_the_environment = given == "in the environment"
    argv, environment = build.invocation(
        "exec", env={"CMD": "ambient"} if in_the_environment else None
    )
    words = [*argv[: argv.index("exec")], "-f", "Makefile", "-f", str(extra)]
    words += ["show-cmd"] if in_the_environment else ["show-cmd", "CMD=typed"]

    done = run(words, environment, cwd=build.root)

    assert done.returncode == 0, done.stderr[-600:]
    assert done.stdout == "[]"


@pytest.mark.parametrize("status", [1, 2, 7, 126, 127])
def test_a_failing_command_shows_the_status_it_exited_with(
    tmp_path: Path, status: int
) -> None:
    build = _a_running_container(tmp_path)
    build.kit.docker.answer("exec", returncode=status)

    done = _with_command(build, "exit-with-the-status")

    assert command_status(done) == status, done.stderr[-600:]


def test_a_successful_command_exits_zero_and_prints_nothing_of_its_own(
    tmp_path: Path,
) -> None:
    build = _a_running_container(tmp_path)

    done = _with_command(build, "true")

    assert done.returncode == 0
    assert (done.stdout, done.stderr) == ("", "")


def test_the_output_of_the_command_comes_through_as_it_was_written(
    tmp_path: Path,
) -> None:
    build = _a_running_container(tmp_path)
    build.kit.docker.answer("exec", stdout="no newline at the end", stderr="to err\n")

    done = _with_command(build, "noisy")

    assert done.returncode == 0
    assert done.stdout == "no newline at the end"
    assert done.stderr == "to err\n"


@pytest.mark.parametrize("blank", ["", "   ", "\n"])
def test_an_empty_cmd_is_refused_before_a_container_is_looked_for(
    tmp_path: Path, blank: str
) -> None:
    build = _a_running_container(tmp_path)

    done = _with_command(build, blank)

    assert command_status(done) == 1, done.stderr[-600:]
    (message,) = _message_lines(done.stderr)
    assert "CMD is empty" in message
    assert f"make exec PROFILE={PROFILE} CMD='" in message
    # The engine's reachability probe is the one call every container target makes
    # first.
    assert [
        call.argv for call in build.kit.docker.calls() if call.argv != ("info",)
    ] == []


def test_cmd_without_a_profile_is_refused_by_the_profile_selection(
    tmp_path: Path,
) -> None:
    build = _a_running_container(tmp_path)
    argv, environment = build.invocation("exec")
    without = [word for word in argv if not word.startswith("PROFILE=")]
    assert len(without) == len(argv) - 1

    done = run(without + ["CMD=id -un"], environment, cwd=build.root)

    assert command_status(done) == 1, done.stderr[-600:]
    assert "PROFILE is not set" in done.stderr
    assert build.kit.docker.calls() == []


def test_a_profile_with_no_container_gets_the_same_message_in_both_forms(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)

    shell = _in_a_terminal(build)
    command = _with_command(build, "id -un")

    assert command_status(command) == command_status(shell) == 1
    assert f"No container for profile '{PROFILE}' exists" in command.stderr
    assert command.stderr == shell.stderr
    assert [
        call for call in build.kit.docker.calls() if call.argv[:1] == ("exec",)
    ] == []


# A `docker` that notes the context an `exec` is aimed at and then hands the call to the
# kit's own stand-in, which records it and answers.
_CONTEXT_NOTING_DOCKER = """#!{interpreter}
import os
import sys

if sys.argv[1:2] == ["exec"]:
    with open({log!r}, "a") as noted:
        noted.write(os.environ.get("DOCKER_CONTEXT", "") + "\\n")
os.execv({real!r} + "/docker", ["docker", *sys.argv[1:]])
"""


def test_both_forms_aim_the_exec_at_the_engine_of_the_profile(tmp_path: Path) -> None:
    """The exec is a plain `docker exec`, so the engine it reaches is the one
    DOCKER_CONTEXT names: the form of the target does not change it."""
    build = _a_running_container(tmp_path)
    folder = tmp_path / "context-bin"
    folder.mkdir()
    seen = tmp_path / "exec-context.log"
    stand_in = folder / "docker"
    stand_in.write_text(
        _CONTEXT_NOTING_DOCKER.format(
            interpreter=sys.executable, log=str(seen), real=str(build.kit.bin_dir)
        ),
        encoding="utf-8",
    )
    stand_in.chmod(0o755)
    argv, environment = build.invocation("exec", ahead=folder)

    shell = _run_in_a_terminal(argv, environment, build.root)
    command = run([*argv, "CMD=id -un"], environment, cwd=build.root)

    assert shell.returncode == command.returncode == 0, command.stderr[-600:]
    assert seen.read_text(encoding="utf-8").splitlines() == [LOCAL_CONTEXT] * 2


def test_exec_help_names_the_command_form() -> None:
    text = _makefile_text()
    row = re.search(r'row "make exec"\s+"both"\s+"([^"]*)"', text)
    assert row is not None, "the help has no row for make exec"
    assert "CMD=" in row.group(1)
    option = re.search(r'row "CMD=[^"]*"\s+""\s+"([^"]*)"', text)
    assert option is not None, "the help OPTIONS section has no row for CMD"
    assert "command line" in option.group(1)


# ---------------------------------------------------------------------------
# what the document says of the command form
# ---------------------------------------------------------------------------


def _exec_section() -> str:
    """The section of the document that describes both forms, on one line."""
    text = _DEVCONTAINER_DOC.read_text(encoding="utf-8")
    start = re.search(rf"^## {re.escape(_EXEC_SECTION)}$", text, re.MULTILINE)
    assert start is not None, f"{_DEVCONTAINER_DOC.name} has no section {_EXEC_SECTION}"
    later = re.search(r"^## ", text[start.end() :], re.MULTILINE)
    end = start.end() + later.start() if later else len(text)
    return collapse(text[start.end() : end])


def test_the_document_says_make_does_not_evaluate_cmd_and_nothing_runs_here() -> None:
    section = _exec_section()

    assert "Make does not evaluate it" in section
    assert "runs, prints and stops nothing on this machine" in section
    for function in ("shell", "info", "error"):
        assert f"`$({function} ...)`" in section
    assert "Make takes nothing out of it" not in section


def test_the_document_says_a_parent_make_reads_cmd_before_this_one_starts() -> None:
    """That nothing in `CMD` runs here holds for this Makefile alone. A `make` that
    runs this one expands what it is given before this one starts, unless it also leaves
    `CMD` out of the environment of its recipes, and the document says so once, next to
    the rule."""
    section = _exec_section()

    assert re.search(r"^unexport CMD$", _makefile_text(), re.MULTILINE)
    assert (
        "This holds for this Makefile alone: a parent `make` that does not "
        "`unexport CMD` expands the `$(...)` in a `CMD` it is given, on its command "
        "line or in its `MAKEFLAGS`, before this one starts, so the text of `CMD` is "
        "input to that parent `make` as well."
    ) in section
    assert section.count("a parent `make` that does not `unexport CMD`") == 1


def test_the_document_says_an_ambient_cmd_is_out_of_every_recipe() -> None:
    """The directive is global, so a `CMD` that is only in the environment is gone from
    the recipe of every target, which the document says in the sentence that says such
    a `CMD` is ignored, and that nothing in the repository reads one."""
    section = _exec_section()

    assert (
        "A `CMD` that is only in the environment, as a CI job may export for its own "
        "reasons, is ignored and the target opens a shell. `unexport CMD` also takes "
        "it out of the environment of the recipe of every target of this Makefile; "
        "nothing in the repository reads one."
    ) in section


def test_the_document_says_what_bash_does_not_see_under_the_command_form() -> None:
    """The default shell is the one the document names, and the fact about the other
    one is stated, not left to the image."""
    default = re.search(
        r'^: "\$\{CONTAINER_SHELL:=([^}]+)\}"',
        _CONFIG_ENV.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert default is not None
    section = _exec_section()

    assert f"The default `CONTAINER_SHELL` is {Path(default.group(1)).name}" in section
    assert "`CONTAINER_SHELL=/bin/bash` a command given with `-lc` sees neither" in (
        section
    )
    assert "returns early for a shell that is not interactive" in section
    assert "depends on the image" not in section


def test_the_document_names_the_error_line_whichever_make_prints_it() -> None:
    """The text before `Error N` is the target's name, and its form depends on the
    version of make."""
    section = _exec_section()

    assert "`Error N` line" in section
    assert "[exec]" not in section


def test_the_document_says_leading_white_space_is_lost() -> None:
    section = _exec_section()

    assert "leading white space (spaces and tabs)" in section
    assert "spaces before the first character" not in section


def test_the_document_says_where_cmd_counts_and_that_no_secret_belongs_in_it() -> None:
    section = _exec_section()

    assert "the `MAKEFLAGS` of a parent make" in section
    assert "process list" in section
    assert "No secret belongs in `CMD`" in section


def test_the_comment_of_the_shell_default_says_it_also_parses_cmd() -> None:
    comment = re.search(
        r'((?:^#.*\n)+)^: "\$\{CONTAINER_SHELL:=',
        _CONFIG_ENV.read_text(encoding="utf-8"),
        re.MULTILINE,
    )
    assert comment is not None, "CONTAINER_SHELL has no comment above its default"
    assert "CMD" in comment.group(1)
