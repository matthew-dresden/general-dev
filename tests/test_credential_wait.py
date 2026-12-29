"""A git credential helper that does not answer ends a remote build, and does not hold
it.

A build that clones origin asks this machine's git for the credential of origin before
it makes or removes anything (`rdc_build_prereqs`), and asks again when it seeds the
clone (`rdc_seed_clone_from_origin`). The call is `git credential fill`, whose only
guard against a prompt is `GIT_TERMINAL_PROMPT=0`, which a helper is free to ignore: Git
Credential Manager does. So the call runs under the `timeout` command for
`CREDENTIAL_HELPER_TIMEOUT` seconds (`.devcontainer/remote-docker/config.env`), and a
helper that does not answer in that time ends the build with a message that names the
host, the helper and the variable, and never the URL.

The helper that never answers is a script that blocks reading a named pipe nothing
writes to, so no case waits by sleeping. Each case that starts one opens the pipe for
writing when it ends, which lets any helper still blocked on it finish. The timeout a
case gives the build is the shortest one the rule accepts, and what a case asserts is
the message and the status, and never how long the build took.
"""

from __future__ import annotations

import errno
import importlib
import math
import os
import re
import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from build_support import WORKSPACE_VOLUME, Build, command_status, engine_changes
from command_wait_support import deadline_seconds
from conftest import _function_body
from credential_shell_support import (
    CREDENTIAL,
    HOST,
    PATH_OF_URL,
    URL,
    ask,
    definitions,
    variables,
)
from docker_stub import command_timeout
from gitfixtures import generated_root
from origin_shell_support import LIB_SH, SHELLS
from profile_select_support import git
from test_build_unverified_python import RELAY_PACKAGES
from test_container_lifecycle import a_container
from test_profile_build_pinned import REF, SHORT_TIMEOUT, _stand_in_path
from test_profile_build_remote import ORIGIN, RemoteBuild
from test_tool_ref import sourced_setting

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"

VARIABLE = "CREDENTIAL_HELPER_TIMEOUT"
ORIGIN_HOST = "git.example.invalid"

_ON_EACH_SHELL = pytest.mark.parametrize("shell", SHELLS.values(), ids=SHELLS)

# The values that are not a whole number of seconds the timeout command can count:
# nothing, a zero, a negative number, a fraction, a unit, a leading zero, white space,
# a number with more digits than any timer takes, and one with a digit more than the
# most the rule allows.
REFUSED = {
    "empty": "",
    "zero": "0",
    "negative": "-1",
    "fractional": "1.5",
    "with a unit": "10s",
    "with a leading zero": "010",
    "with a space before": " 5",
    "with a space after": "5 ",
    "huge": "9" * 20,
    "one digit too many": "1" + "0" * 8,
}


@contextmanager
def a_pipe_nothing_writes_to(tmp_path: Path) -> Iterator[Path]:
    """A named pipe that a process blocks on when it reads it, since nothing writes to
    it.

    The pipe is opened for writing when the block ends, which lets a process that is
    still blocked on it finish, however the case ended.
    """
    fifo = tmp_path / "never-written"
    os.mkfifo(fifo)
    try:
        yield fifo
    finally:
        try:
            writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        except OSError as error:
            # No reader has the pipe open, so no process is blocked on it.
            if error.errno != errno.ENXIO:
                raise
        else:
            os.close(writer)


@contextmanager
def a_helper_that_never_answers(
    tmp_path: Path, *, answers_once_first: bool = False, ignores_term: bool = False
) -> Iterator[str]:
    """The `credential.helper` setting of a helper that blocks reading a named pipe that
    nothing writes to.

    With `answers_once_first` the first ask is answered at once and every later one
    blocks, which is a helper that answers the check before the build and not the
    clone. With `ignores_term` the helper does not end on the `TERM` signal that the
    bound sends, so only git ending ends the call.
    """
    with a_pipe_nothing_writes_to(tmp_path) as fifo:
        counter = tmp_path / "asked-once"
        blocks = f'read -r line < "{fifo}"\n'
        if answers_once_first:
            body = (
                f'if [ -e "{counter}" ]; then {blocks.strip()}; fi\n'
                f': > "{counter}"\n'
                f"printf 'username=%s\\npassword=%s\\n' "
                f"{CREDENTIAL[0]} {CREDENTIAL[1]}\n"
            )
        else:
            body = blocks
        trap = "trap '' TERM\n" if ignores_term else ""
        script = tmp_path / "helper-that-never-answers"
        script.write_text(
            "#!/bin/sh\n" + trap + "cat > /dev/null\n" + body, encoding="utf-8"
        )
        script.chmod(0o755)
        yield str(script)


def a_helper_that_logs_and_answers(tmp_path: Path) -> tuple[str, Path]:
    """The `credential.helper` setting of a helper that answers and records that it was
    asked, and the file it records in."""
    log = tmp_path / "helper-was-asked"
    return (
        f"!f() {{ echo asked >> '{log}'; echo username={CREDENTIAL[0]}; "
        f"echo password={CREDENTIAL[1]}; }}; f",
        log,
    )


def _refused_for_the_wait(build: RemoteBuild, seconds: str) -> None:
    """The build ended with exit status 1 and said which helper did not answer, for
    which host, and what to do, and printed no part of the URL."""
    done = build.done
    printed = done.stdout + done.stderr
    assert done.returncode == 1, done.stderr[-800:]
    assert f"did not answer for {ORIGIN_HOST} within {seconds}s" in done.stderr, (
        done.stderr
    )
    assert "credential helper" in done.stderr
    assert VARIABLE in done.stderr, "the message names the variable that bounds it"
    assert "gh auth login" in done.stderr, "and what to store the credential with"
    assert f"{VARIABLE}=<seconds> make build PROFILE=" in done.stderr, (
        "and how to wait longer"
    )
    assert ORIGIN not in printed
    assert "team/general-dev" not in printed, "no part of the URL"
    assert "no git credentials" not in done.stderr, (
        "a helper that did not answer is not one that holds nothing"
    )


# ---------------------------------------------------------------------------
# the build
# ---------------------------------------------------------------------------


@_ON_EACH_SHELL
@pytest.mark.parametrize("kind", ["ssh", "ec2"])
def test_a_helper_that_never_answers_ends_the_check_before_anything_is_made(
    tmp_path: Path, kind: str, shell: str
) -> None:
    with a_helper_that_never_answers(tmp_path) as helper:
        build = RemoteBuild(
            tmp_path,
            kind,
            credential_helper=helper,
            login_shell=shell,
            CREDENTIAL_HELPER_TIMEOUT=SHORT_TIMEOUT,
        )

    _refused_for_the_wait(build, SHORT_TIMEOUT)
    assert engine_changes(build.kit) == [], "nothing was made, started or removed"
    assert [line for line in build.kit.docker.lines() if "volume" in line] == [], (
        "the engine was not asked about a volume"
    )
    assert build.kit.devcontainer.calls() == [], "the devcontainer CLI was not reached"


@_ON_EACH_SHELL
def test_a_helper_that_ignores_term_does_not_hold_the_build(
    tmp_path: Path, shell: str
) -> None:
    """The bound ends the call with `TERM` and sends no `KILL`. git ends on `TERM`
    whatever its helper does, so a helper that ignores it does not hold the build."""
    with a_helper_that_never_answers(tmp_path, ignores_term=True) as helper:
        build = RemoteBuild(
            tmp_path,
            "ssh",
            credential_helper=helper,
            login_shell=shell,
            CREDENTIAL_HELPER_TIMEOUT=SHORT_TIMEOUT,
        )

    _refused_for_the_wait(build, SHORT_TIMEOUT)
    assert engine_changes(build.kit) == [], "nothing was made, started or removed"


@_ON_EACH_SHELL
def test_what_git_printed_before_the_time_ran_out_is_never_printed(
    tmp_path: Path, shell: str
) -> None:
    """A git that has printed a credential and then waits has answered nothing: its
    output stays in the variable the call reads it into, and neither it nor the query
    string of the URL is in what the refusal prints."""
    user = f"partial-user-{uuid.uuid4().hex}"
    secret = f"partial-secret-{uuid.uuid4().hex}"
    token = f"query-token-{uuid.uuid4().hex}"
    with a_pipe_nothing_writes_to(tmp_path) as fifo:
        stand_in = tmp_path / "bin" / "git"
        stand_in.parent.mkdir()
        stand_in.write_text(
            "#!/bin/sh\ncat > /dev/null\n"
            f"printf 'username=%s\\npassword=%s\\n' {user} {secret}\n"
            f'read -r line < "{fifo}"\n',
            encoding="utf-8",
        )
        stand_in.chmod(0o755)
        script = tmp_path / "ask.sh"
        script.write_text(
            "set -euo pipefail\n"
            f'source "{LIB_SH}"\n'
            "RDC_COMMAND=build\nPROFILE=demo\n"
            f"{definitions()}"
            f"rdc_git_credentials '{URL}?token={token}' > /dev/null\n"
            'echo "the call returned"\n',
            encoding="utf-8",
        )

        done = subprocess.run(
            [shell, str(script)],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            env={
                "PATH": os.pathsep.join([str(stand_in.parent), os.environ["PATH"]]),
                "HOME": str(tmp_path),
                VARIABLE: SHORT_TIMEOUT,
            },
            check=False,
            timeout=command_timeout(),
        )

    printed = done.stdout + done.stderr
    assert done.returncode == 1, printed
    assert f"did not answer for {HOST} within {SHORT_TIMEOUT}s" in printed, printed
    assert "the call returned" not in done.stdout, "the script was ended"
    for value in (user, secret, token):
        assert value not in printed, f"the output holds {value[:14]}...: {printed!r}"


@_ON_EACH_SHELL
def test_a_helper_that_answers_the_check_and_not_the_clone_ends_the_seed(
    tmp_path: Path, shell: str
) -> None:
    """The credential is asked for again when the clone is seeded, so a helper that
    answers once and then waits holds the second ask, and the bound is in that call
    too. The workspace volume is made after the ask, so it is not made."""
    with a_helper_that_never_answers(tmp_path, answers_once_first=True) as helper:
        build = RemoteBuild(
            tmp_path,
            "ssh",
            credential_helper=helper,
            login_shell=shell,
            CREDENTIAL_HELPER_TIMEOUT=SHORT_TIMEOUT,
        )

    _refused_for_the_wait(build, SHORT_TIMEOUT)
    assert (tmp_path / "asked-once").exists(), "the first ask was answered"
    changes = engine_changes(build.kit)
    assert not [
        line for line in changes if line.split()[0] == "run" and "claude" not in line
    ], "nothing was cloned"
    assert not [
        line
        for line in changes
        if line.startswith("volume create") and line.split()[-1] == WORKSPACE_VOLUME
    ], "the workspace volume was not made"
    assert [
        call for call in build.kit.devcontainer.calls() if call.argv[0] == "up"
    ] == [], "no container was built"


def test_a_pinned_build_of_the_local_engine_ends_at_a_helper_that_never_answers(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    with a_helper_that_never_answers(tmp_path) as helper:
        git(build.root, "config", "credential.helper", helper)

        done = build.make("build", **{VARIABLE: SHORT_TIMEOUT})

    assert command_status(done) == 1, done.stderr[-800:]
    assert f"did not answer for {ORIGIN_HOST} within {SHORT_TIMEOUT}s" in done.stderr
    assert f"{VARIABLE}=<seconds> make build PROFILE=" in done.stderr
    assert "team/general-dev" not in done.stderr
    assert engine_changes(build.kit) == []
    assert build.kit.devcontainer.calls() == []


def test_a_rebuild_ends_at_a_helper_that_never_answers_before_it_removes_anything(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path, tool_ref=REF)
    a_container(build)
    with a_helper_that_never_answers(tmp_path) as helper:
        git(build.root, "config", "credential.helper", helper)

        done = build.make("rebuild", **{VARIABLE: SHORT_TIMEOUT})

    assert command_status(done) == 1, done.stderr[-800:]
    assert f"{VARIABLE}=<seconds> make rebuild PROFILE=" in done.stderr
    assert engine_changes(build.kit) == [], "a rebuild that is refused destroys nothing"


@_ON_EACH_SHELL
@pytest.mark.parametrize("value", REFUSED.values(), ids=REFUSED)
def test_a_wait_that_is_not_whole_seconds_is_refused_by_name_before_anything_is_made(
    tmp_path: Path, value: str, shell: str
) -> None:
    helper, log = a_helper_that_logs_and_answers(tmp_path)

    build = RemoteBuild(
        tmp_path,
        "ssh",
        credential_helper=helper,
        login_shell=shell,
        CREDENTIAL_HELPER_TIMEOUT=value,
    )

    done = build.done
    assert done.returncode == 1, done.stderr[-800:]
    assert (
        f"{VARIABLE} is '{value}', which is not a whole number of seconds of 1 or more"
        in done.stderr
    ), done.stderr
    assert "no unit" in done.stderr, "and the message says what a value looks like"
    assert f"{VARIABLE}=<seconds> make build PROFILE=" in done.stderr
    assert not log.exists(), "the helper was not asked with it"
    assert engine_changes(build.kit) == []
    assert build.kit.devcontainer.calls() == []


def _whole_seconds(multiple: int = 1) -> str:
    """`multiple` times the deadline of this suite, as whole seconds written as digits:
    a bound that a helper which answers at once meets, whatever the machine's load."""
    return str(math.ceil(deadline_seconds()) * multiple)


# Whole seconds the rule accepts. The bounds come from the deadline of the suite and
# not from a number written here, so no case needs a real `git credential fill` to
# finish inside a time of its own, and the most digits the rule allows is a bound that
# no case can reach.
ACCEPTED_MULTIPLES = {"the deadline": 1, "ten times the deadline": 10}
MOST_DIGITS = "9" * 8


@_ON_EACH_SHELL
@pytest.mark.parametrize(
    "multiple", ACCEPTED_MULTIPLES.values(), ids=ACCEPTED_MULTIPLES
)
def test_a_wait_that_is_whole_seconds_is_used(
    tmp_path: Path, multiple: int, shell: str
) -> None:
    helper, log = a_helper_that_logs_and_answers(tmp_path)

    build = RemoteBuild(
        tmp_path,
        "ssh",
        credential_helper=helper,
        login_shell=shell,
        CREDENTIAL_HELPER_TIMEOUT=_whole_seconds(multiple),
    )

    assert build.done.returncode == 0, build.done.stderr[-800:]
    assert log.exists(), "the helper was asked"


@_ON_EACH_SHELL
def test_a_wait_of_the_most_digits_the_rule_allows_is_used(
    tmp_path: Path, shell: str
) -> None:
    helper, log = a_helper_that_logs_and_answers(tmp_path)

    build = RemoteBuild(
        tmp_path,
        "ssh",
        credential_helper=helper,
        login_shell=shell,
        CREDENTIAL_HELPER_TIMEOUT=MOST_DIGITS,
    )

    assert build.done.returncode == 0, build.done.stderr[-800:]
    assert log.exists(), "the helper was asked"


@_ON_EACH_SHELL
def test_a_helper_that_answers_in_time_is_used_with_the_bound_in_place(
    tmp_path: Path, shell: str
) -> None:
    build = RemoteBuild(
        tmp_path, "ssh", login_shell=shell, CREDENTIAL_HELPER_TIMEOUT=_whole_seconds()
    )

    assert build.done.returncode == 0, build.done.stderr[-800:]
    (clone,) = [call for call in build.runs() if call.stdin and "clone" in call.stdin]
    assert clone.stdin is not None
    assert build.secret in clone.stdin, "the credential reaches the clone"


@_ON_EACH_SHELL
def test_a_helper_that_exits_with_a_failure_is_still_the_answer_nothing_is_stored(
    tmp_path: Path, shell: str
) -> None:
    helper = tmp_path / "helper-that-fails"
    helper.write_text("#!/bin/sh\ncat > /dev/null\nexit 1\n", encoding="utf-8")
    helper.chmod(0o755)

    build = RemoteBuild(
        tmp_path,
        "ssh",
        credential_helper=str(helper),
        login_shell=shell,
        CREDENTIAL_HELPER_TIMEOUT="30",
    )

    done = build.done
    assert done.returncode == 1, done.stderr[-800:]
    assert f"no git credentials for {ORIGIN_HOST}" in done.stderr, done.stderr
    assert "did not answer" not in done.stderr
    assert engine_changes(build.kit) == []


# ---------------------------------------------------------------------------
# the call, alone: what each status of git means
# ---------------------------------------------------------------------------

# What each status of the call is read as. 124 is `timeout`'s own, 125 to 127 are
# `timeout` failing or not running git, and above 128 is 128 plus the number of the
# signal that ended it. 128 is what git itself exits with when it holds no credential,
# so it is the answer "nothing is stored", as are the statuses below 124.
NOTHING_STORED = (1, 2, 128)
NOT_ANSWERED = (125, 126, 127, 129, 137, 143)


@_ON_EACH_SHELL
def test_a_git_that_answers_gives_its_user_then_its_secret_and_is_told_not_to_prompt(
    tmp_path: Path, shell: str
) -> None:
    asked = ask(tmp_path, 0, seconds="30", login_shell=shell)

    assert asked.done.returncode == 0, asked.done.stderr
    assert asked.done.stdout.splitlines() == [
        "direct call returned",
        f"substitution: [{CREDENTIAL[0]}",
        f"{CREDENTIAL[1]}]",
    ]
    assert asked.argv == "credential fill"
    assert asked.stdin == f"url={URL}\n\n", "git is asked about the whole URL"
    assert asked.environment == ["GCM_INTERACTIVE=false", "GIT_TERMINAL_PROMPT=0"]


@_ON_EACH_SHELL
@pytest.mark.parametrize("status", NOTHING_STORED)
def test_a_git_that_exits_with_a_failure_holds_nothing_and_does_not_end_the_script(
    tmp_path: Path, status: int, shell: str
) -> None:
    asked = ask(tmp_path, status, seconds="30", login_shell=shell)

    assert asked.done.returncode == 0, asked.done.stderr
    assert "direct call returned" in asked.done.stdout, "an empty answer is no failure"
    assert "substitution: []" in asked.done.stdout


@_ON_EACH_SHELL
def test_a_call_that_ran_out_of_time_is_refused_naming_the_host_and_never_the_url(
    tmp_path: Path, shell: str
) -> None:
    asked = ask(tmp_path, 124, seconds="30", login_shell=shell)

    assert asked.done.returncode == 1, asked.done.stdout
    assert "direct call returned" not in asked.done.stdout, "the script was ended"
    stderr = asked.done.stderr
    assert f"did not answer for {HOST} within 30s" in stderr, stderr
    assert VARIABLE in stderr and "gh auth login" in stderr
    assert URL not in stderr and PATH_OF_URL not in stderr


@_ON_EACH_SHELL
@pytest.mark.parametrize("status", NOT_ANSWERED)
def test_a_call_ended_by_a_signal_or_by_timeout_failing_is_not_read_as_nothing(
    tmp_path: Path, status: int, shell: str
) -> None:
    asked = ask(tmp_path, status, seconds="30", login_shell=shell)

    assert asked.done.returncode == 1, asked.done.stdout
    assert "direct call returned" not in asked.done.stdout
    assert f"ended with status {status}" in asked.done.stderr, asked.done.stderr
    assert "did not answer" in asked.done.stderr
    assert HOST in asked.done.stderr and URL not in asked.done.stderr


# What `rdc_build_prereqs` calls, each as a function that notes its name in the file
# named by the first argument, so a case reads the order in which the checks were made.
# `git` answers nothing, so no checkout needs to exist.
_PREREQS_COLLABORATORS = r"""
calls="$1"
note() { printf '%s\n' "$1" >> "$calls"; }
rdc_require_build_selection() { note selection; }
rd_require_cmd() { note "tool $1"; }
rdc_timeout_command() { note "timer for $1"; printf 'timeout\n'; }
rdc_origin_url() { note origin; printf 'https://git.example.invalid/x.git\n'; }
rdc_backend() { printf '%s\n' "$BACKEND"; }
rdc_refuse_no_origin() { note refuse-no-origin; exit 1; }
rdc_require_https_origin() { note https; }
rdc_require_branch_on_origin() { note branch; }
rdc_require_shell_env() { note shell-env; }
rd_engine_kind() { printf 'ssh\n'; }
rdc_origin_credentials() { note credentials; }
rdc_resolve_tool_ref() { note resolve; }
git() { :; }
"""

# The builds that clone origin, and the one that does not.
_BUILDS = {
    "a remote engine that pins nothing": ("remote", "", True),
    "a remote engine that pins a tool_ref": ("remote", REF, True),
    "a local engine that pins a tool_ref": ("local", REF, True),
    "a local engine that pins nothing": ("local", "", False),
}


@_ON_EACH_SHELL
@pytest.mark.parametrize("backend,tool_ref,clones", _BUILDS.values(), ids=_BUILDS)
def test_a_build_that_clones_origin_looks_for_the_timer_with_the_other_tools(
    tmp_path: Path, backend: str, tool_ref: str, clones: bool, shell: str
) -> None:
    """The check comes before origin is read and before the fetch of the branch from it,
    so a machine with no timer is refused as one with no git is, and not after a call
    that nothing bounds."""
    body = _function_body(
        "rdc_build_prereqs", _CONTAINER_SH.read_text(encoding="utf-8")
    )
    relay_tools = _function_body(
        "rd_require_relay_tools", LIB_SH.read_text(encoding="utf-8")
    )
    script = tmp_path / "prereqs.sh"
    script.write_text(
        f"set -euo pipefail\n{variables()}rdc_build_prereqs() {{\n{body}\n}}\n"
        f"rd_require_relay_tools() {{\n{relay_tools}\n}}\n"
        f"{_PREREQS_COLLABORATORS}rdc_build_prereqs\n",
        encoding="utf-8",
    )
    calls = tmp_path / "calls.txt"

    done = subprocess.run(
        [shell, str(script), str(calls)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "BACKEND": backend,
            "TOOL_REF": tool_ref,
            "DEVCONTAINER_CLI": "devcontainer",
            "REPO_ROOT": str(tmp_path),
        },
        check=False,
        timeout=command_timeout(),
    )

    assert done.returncode == 0, done.stderr
    noted = calls.read_text(encoding="utf-8").splitlines()
    asked = [f"tool {tool}" for tool in RELAY_PACKAGES]
    assert [line for line in noted if line in asked] == asked, (
        f"the real check of the relay tools asks for each of them: {noted}"
    )
    timers = [line for line in noted if line.startswith("timer for ")]
    if not clones:
        assert timers == [], f"a build that clones nothing asks for no timer: {noted}"
        return
    assert len(timers) == 1, f"the timer is looked for once: {noted}"
    assert "credential" in timers[0], "and it says what it is for"
    at = noted.index(timers[0])
    for later in ("origin", "branch", "https", "shell-env", "credentials", "resolve"):
        if later in noted:
            assert at < noted.index(later), f"the timer comes after {later}: {noted}"
    assert noted.index("tool python3") < at, f"the other tools come first: {noted}"


@_ON_EACH_SHELL
def test_a_machine_with_neither_timeout_nor_gtimeout_is_refused_for_the_credential_call(
    tmp_path: Path, shell: str
) -> None:
    path = _stand_in_path(tmp_path, "sed", "tr")

    asked = ask(
        tmp_path, 0, seconds="30", login_shell=shell, path=str(path), stand_in=False
    )

    assert asked.done.returncode == 1, asked.done.stdout
    stderr = asked.done.stderr
    assert "Neither timeout nor gtimeout is installed" in stderr, stderr
    assert "credential helper" in stderr, "it says what needed the call bounded"
    assert "coreutils" in stderr, "and what to install"
    assert asked.argv == "", "git was not run unbounded"


# ---------------------------------------------------------------------------
# the setting
# ---------------------------------------------------------------------------


def test_the_variables_that_stop_git_prompting_are_the_ones_the_python_side_sets() -> (
    None
):
    """`gitcreds` tells every `git credential fill` of the Mac the same two variables,
    and a build tells its own, so one list cannot change without the other."""
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    listed = re.findall(r"^RDC_NO_PROMPT_ENV=\((.*)\)$", text, re.MULTILINE)
    assert len(listed) == 1, f"container.sh lists {len(listed)} no-prompt lines"
    shell_side = dict(word.split("=", 1) for word in listed[0].split())

    gitcreds = importlib.import_module("devcontainer_config.gitcreds")

    assert shell_side == gitcreds._NO_PROMPT_ENV
    assert set(shell_side) == {"GIT_TERMINAL_PROMPT", "GCM_INTERACTIVE"}


def test_config_env_gives_a_credential_wait_the_rule_accepts_and_the_docs_state(
    tmp_path: Path,
) -> None:
    home = generated_root(tmp_path)
    text = (_ROOT / "docs" / "environment-files.md").read_text(encoding="utf-8")

    default = sourced_setting(VARIABLE, home, {})
    chosen = sourced_setting(VARIABLE, home, {VARIABLE: "7"})
    empty = sourced_setting(VARIABLE, home, {VARIABLE: ""})

    assert default.isdecimal() and default == str(int(default)) and int(default) >= 1
    assert chosen == "7"
    assert empty == "", "an empty value stays empty, so the build refuses it by name"
    assert f"`{VARIABLE}`: `{default}` seconds" in text


def test_the_credential_wait_is_declared_once_and_documented_once() -> None:
    config = (_ROOT / ".devcontainer" / "remote-docker" / "config.env").read_text(
        encoding="utf-8"
    )
    declared = [
        line for line in config.splitlines() if VARIABLE in line and "${" in line
    ]
    documents = [
        path.relative_to(_ROOT).as_posix()
        for path in sorted((_ROOT / "docs").glob("*.md"))
        if f"`{VARIABLE}`: `" in path.read_text(encoding="utf-8")
    ]

    assert len(declared) == 1, declared
    assert documents == ["docs/environment-files.md"]


def test_no_function_of_the_credential_call_writes_a_number_of_seconds() -> None:
    """The wait is the variable's and the default is `config.env`'s, so no function
    that makes the call writes a number of seconds."""
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    for name in ("rdc_git_credentials", "rdc_origin_credentials"):
        numbers = re.findall(r"(?<![\w$'-])\d{2,}(?!\w)", _function_body(name, text))
        assert numbers == [], f"{name} writes {numbers}"


def test_the_one_call_of_git_credential_fill_is_bounded_and_told_not_to_prompt() -> (
    None
):
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    calls = [
        line
        for line in text.splitlines()
        if "credential fill" in line and not line.lstrip().startswith("#")
    ]

    assert len(calls) == 1, calls
    assert '"$timer" "$CREDENTIAL_HELPER_TIMEOUT"' in calls[0], calls[0]
    assert "${RDC_NO_PROMPT_ENV[@]}" in calls[0], calls[0]


def test_every_caller_of_the_credential_calls_stops_the_run_when_they_refuse() -> None:
    """These functions run in a command substitution, where their `exit` ends only that
    subshell, so each caller ends the run with the status it gave. A caller of the
    credential asks, and of the timer they need, is a line that reads one."""
    asks = ("rdc_origin_credentials", "rdc_git_credentials", "rdc_timeout_command")
    reads = [
        line.strip()
        for line in _CONTAINER_SH.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
        and any(f"$({name} " in line for name in asks)
    ]

    for name in asks:
        assert [line for line in reads if f"$({name} " in line], f"{name} has no caller"
    for line in reads:
        assert line.endswith("|| exit $?"), (
            f"a caller does not stop on a refusal: {line}"
        )
