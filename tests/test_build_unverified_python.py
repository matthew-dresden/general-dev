"""A build whose image holds an interpreter nothing verified is refused.

The Python feature verifies Python 3.14 and later with cosign, and when it cannot fetch
cosign it installs the interpreter anyway and prints a warning line. The devcontainer
CLI exits 0, so the build used to go on and produce the image. `rd_devcontainer_up`, the
one function every build runs `devcontainer up` through, now relays what the CLI prints
as it prints it and refuses a build whose log holds that line.

These cases run the real `make` over a disposable checkout (`tests/build_support.py`)
with stand-ins for `docker`, `devcontainer` and `code` first on PATH
(`tests/docker_stub.py`), and the stand-in for `devcontainer` prints the log the case
gives it. The line is built from the two constants `lib.sh` names it with, so a case
never holds a copy of the text. The output of a run is read as bytes, so a carriage
return or a missing final newline is what the build printed and not what a decoder made
of it. No engine, no CLI and no cosign is reached.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from build_support import BUILT_CONTAINER, PROFILE, Build, command_status
from docker_stub import command_timeout, run
from held_build_support import build_in_its_own_group, read_until
from markdown_blocks import collapse
from test_container_lifecycle import (
    CONTAINER_NAME,
    IMAGE,
    IMAGE_FORMAT,
    NAME_FORMAT,
    a_container,
)
from test_docs_structure import _defined_targets, _named_targets

_ROOT = Path(__file__).resolve().parents[1]
_REMOTE_DOCKER = _ROOT / ".devcontainer" / "remote-docker"
_LIB = _REMOTE_DOCKER / "lib.sh"

# The two constants of `lib.sh` the line is made of: what the feature starts its warning
# with, and the phrase that says the interpreter was not verified.
PREFIX_NAME = "RD_FEATURE_WARNING_PREFIX"
MARKER_NAME = "RD_UNVERIFIED_INSTALL_MARKER"

# What the refusal says first, and the line the build prints before it runs the CLI.
HEADING = "The image build installed an interpreter without verifying its signature"
BUILDING = "building, this runs the image build"

# A command the refusal names, with the profile it names.
_COMMAND = re.compile(r"make ([a-z][a-z0-9-]*) PROFILE=([A-Za-z0-9_.-]+)")

# Where the relay of a build keeps its files, by the prefix of the folder's name.
RELAY_FOLDERS = "rd-up.*"


def _shell(script: str, *arguments: str, cwd: Path = _ROOT) -> str:
    """What `script` prints, run by a shell that has sourced `lib.sh`."""
    done = run(
        ["bash", "-c", f'. "$1"; shift; {script}', "bash", str(_LIB), *arguments],
        {"PATH": os.environ["PATH"]},
        cwd=cwd,
    )
    assert done.returncode == 0, f"{script!r} failed: {done.stderr.strip()}"
    return done.stdout


def _constant(name: str) -> str:
    """The value `lib.sh` gives the constant `name`."""
    done = run(
        ["bash", "-c", '. "$1" && printf %s "${!2}"', "bash", str(_LIB), name],
        {"PATH": os.environ["PATH"]},
        cwd=_ROOT,
    )
    assert done.returncode == 0, f"lib.sh defines no {name}: {done.stderr.strip()}"
    assert done.stdout, f"lib.sh gives {name} no value"
    return done.stdout


def _warning(version: str) -> str:
    """The line the feature prints when it installs `version` without verifying it."""
    prefix, marker = _constant(PREFIX_NAME), _constant(MARKER_NAME)
    return f"{prefix} Installing Python {version} {marker}"


def _version() -> str:
    """A version number that is the case's own."""
    numbers = uuid.uuid4().int
    return f"3.{numbers % 90 + 10}.{numbers // 100 % 90 + 10}"


def _noise(count: int = 4) -> list[str]:
    """Lines of a build log that say nothing about verification, each its own."""
    return [f"#{number + 5} {uuid.uuid4().hex}" for number in range(count)]


@dataclass(frozen=True)
class Log:
    """What the stand-in for `devcontainer up` prints on each stream, exactly."""

    stdout: str = ""
    stderr: str = ""


def _make(
    build: Build, target: str = "build", **env: str
) -> subprocess.CompletedProcess[str]:
    """`make <target>` over the checkout, with its output decoded as it was written.

    `text=True` would turn a carriage return into a newline, so the bytes are decoded
    here, and a case sees every byte the build printed.
    """
    argv, environment = build.invocation(target, env=env)
    done = subprocess.run(
        argv,
        env=environment,
        cwd=build.root,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=command_timeout(),
        check=False,
    )
    return subprocess.CompletedProcess(
        argv, done.returncode, done.stdout.decode(), done.stderr.decode()
    )


def _prints(
    build: Build, log: Log, *, returncode: int = 0, until: Sequence[str] = ()
) -> None:
    """Make `devcontainer up` print `log` and exit with `returncode`, until a call that
    holds the tokens `until` has been made."""
    build.kit.devcontainer.answer(
        "up", stdout=log.stdout, stderr=log.stderr, returncode=returncode, until=until
    )


def _the_build_made_a_container(build: Build) -> None:
    """Answer as an engine does for the container `devcontainer up` made: its name, and
    the image it runs."""
    docker = build.kit.docker
    docker.answer(
        "inspect", BUILT_CONTAINER, NAME_FORMAT, stdout=f"/{CONTAINER_NAME}\n"
    )
    docker.answer("inspect", BUILT_CONTAINER, IMAGE_FORMAT, stdout=f"{IMAGE}\n")


def _refused(done: subprocess.CompletedProcess[str]) -> str:
    """What the refusal says, without the colors, after asserting that the build ended
    with one."""
    assert command_status(done) == 1, done.stderr[-600:]
    assert HEADING in done.stderr, done.stderr[-600:]
    return re.sub(r"\x1b\[[0-9;]*m", "", done.stderr.split(HEADING, 1)[1])


# ---------------------------------------------------------------------------
# where in the log the line is, and how it is written
# ---------------------------------------------------------------------------

# A case builds the log from the line and four lines of noise, and says which text of
# the log the refusal quotes: the line as it was printed, without its line ending.
LogOf = Callable[[str, list[str]], tuple[Log, str]]


def _in_the_middle(line: str, noise: list[str]) -> tuple[Log, str]:
    lines = [*noise[:2], line, *noise[2:]]
    return Log(stderr="\n".join(lines) + "\n"), line


def _first(line: str, noise: list[str]) -> tuple[Log, str]:
    return Log(stderr="\n".join([line, *noise]) + "\n"), line


def _last(line: str, noise: list[str]) -> tuple[Log, str]:
    return Log(stderr="\n".join([*noise, line]) + "\n"), line


def _unterminated(line: str, noise: list[str]) -> tuple[Log, str]:
    return Log(stderr="\n".join([*noise, line])), line


def _with_carriage_returns(line: str, noise: list[str]) -> tuple[Log, str]:
    lines = [*noise[:2], line, *noise[2:]]
    return Log(stderr="\r\n".join(lines) + "\r\n"), line


def _in_upper_case(line: str, noise: list[str]) -> tuple[Log, str]:
    shouted = line.upper()
    return _in_the_middle(shouted, noise)[0], shouted


def _with_extra_spacing(line: str, noise: list[str]) -> tuple[Log, str]:
    spread = line.replace(" ", "   ")
    return _in_the_middle(spread, noise)[0], spread


def _after_a_step_prefix(line: str, noise: list[str]) -> tuple[Log, str]:
    """BuildKit's plain progress puts the step and the second before every line."""
    stepped = f"#12 {uuid.uuid4().int % 90 + 10}.{uuid.uuid4().int % 900 + 100} {line}"
    return _in_the_middle(stepped, noise)[0], stepped


def _on_standard_output(line: str, noise: list[str]) -> tuple[Log, str]:
    lines = [*noise[:2], line, *noise[2:]]
    return Log(stdout="\n".join(lines) + "\n"), line


MATCHED: dict[str, LogOf] = {
    "in the middle": _in_the_middle,
    "on the first line": _first,
    "on the last line": _last,
    "on a last line with no newline": _unterminated,
    "with carriage returns": _with_carriage_returns,
    "in upper case": _in_upper_case,
    "with extra spacing": _with_extra_spacing,
    "after a BuildKit step prefix": _after_a_step_prefix,
    "on standard output": _on_standard_output,
}


@pytest.mark.parametrize("name", MATCHED)
def test_a_log_with_the_warning_line_is_refused_and_every_byte_of_it_was_printed(
    tmp_path: Path, name: str
) -> None:
    build = Build(tmp_path)
    log, quoted = MATCHED[name](_warning(_version()), _noise())
    _prints(build, log)

    done = _make(build)

    message = _refused(done)
    assert quoted in message, "the refusal quotes the line the feature printed"
    assert log.stderr in done.stderr, "what the CLI wrote to stderr was not changed"
    assert log.stdout in done.stdout, "what the CLI wrote to stdout was not changed"
    if log.stderr:
        assert done.stderr.index(log.stderr) < done.stderr.index(HEADING), (
            "the log comes before the refusal"
        )
    if log.stdout:
        assert done.stdout.index(BUILDING) < done.stdout.index(log.stdout), (
            "what the build printed before the CLI ran is where it was"
        )


def _line_to_leave_alone(kind: str) -> str:
    """A line near the warning that the check must not count, by what it lacks."""
    prefix, marker = _constant(PREFIX_NAME), _constant(MARKER_NAME)
    version = _version()
    lines = {
        "no warning at all": f"#9 {uuid.uuid4().hex}",
        "the prefix is missing": f"Installing Python {version} {marker}",
        "the phrase is another": (
            f"{prefix} Installing Python {version} with signature verification"
        ),
        "the phrase comes first": f"{marker} {prefix} Installing Python {version}",
        "the feature's second line": (
            f"{prefix} This is expected for newly released versions of Python"
        ),
    }
    return lines[kind]


@pytest.mark.parametrize(
    "kind",
    [
        "no warning at all",
        "the prefix is missing",
        "the phrase is another",
        "the phrase comes first",
        "the feature's second line",
    ],
)
def test_a_log_without_the_warning_line_is_not_refused_and_prints_as_it_was(
    tmp_path: Path, kind: str
) -> None:
    build = Build(tmp_path)
    log = Log(
        stdout=f"{uuid.uuid4().hex}\n",
        stderr="\n".join([*_noise(), _line_to_leave_alone(kind)]),
    )
    _prints(build, log)

    done = _make(build)

    assert done.returncode == 0, done.stderr[-600:]
    assert HEADING not in done.stderr
    assert done.stderr == log.stderr, (
        "everything on stderr is the CLI's, and it ends where the CLI ended"
    )
    assert log.stdout in done.stdout


def test_every_warning_line_of_the_log_is_quoted_whichever_stream_it_was_on(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    on_stderr, on_stdout = _warning(_version()), _warning(_version())
    _prints(build, Log(stdout=f"{on_stdout}\n", stderr=f"{on_stderr}\n"))

    message = _refused(_make(build))

    assert on_stderr in message and on_stdout in message


# ---------------------------------------------------------------------------
# what is not the build's to hide
# ---------------------------------------------------------------------------


def test_a_cli_that_fails_has_its_own_status_reported_whatever_its_log_holds(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    status = uuid.uuid4().int % 100 + 3
    log, _ = _in_the_middle(_warning(_version()), _noise())
    _prints(build, log, returncode=status)

    done = _make(build)

    assert command_status(done) == 1
    assert f"The devcontainer build failed (exit {status})" in done.stderr
    assert HEADING not in done.stderr, "the failure is not reworded"
    assert log.stderr in done.stderr


# ---------------------------------------------------------------------------
# the two names of the line
# ---------------------------------------------------------------------------


def _flattened(path: Path) -> str:
    """The text of `path` as one line in lower case, with the mark of a comment and the
    breaks of a line taken out, so a phrase wrapped over two comment lines is found."""
    lines = [
        re.sub(r"^\s*#\s?", "", line)
        for line in path.read_text(encoding="utf-8").splitlines()
    ]
    return collapse(" ".join(lines)).lower()


@pytest.mark.parametrize("name", [PREFIX_NAME, MARKER_NAME])
def test_each_name_of_the_line_is_spelled_once_in_the_scripts_of_a_build(
    name: str,
) -> None:
    text = _constant(name).lower()
    scripts = sorted(_REMOTE_DOCKER.glob("*.sh")) + [_ROOT / "Makefile"]

    copies = {
        path.name: _flattened(path).count(text)
        for path in scripts
        if text in _flattened(path)
    }

    assert copies == {"lib.sh": 1}, f"{name} is spelled out outside its constant"


def _lines_found(tmp_path: Path, log: str, assignments: str = "") -> list[str]:
    """What `rd_unverified_install_lines` finds in `log`, run after `assignments`."""
    file = tmp_path / f"log-{uuid.uuid4().hex}"
    file.write_text(log, encoding="utf-8")
    found = _shell(
        f'{assignments or ":"}; rd_unverified_install_lines "$1"',
        str(file),
        cwd=tmp_path,
    )
    return found.splitlines()


def test_the_check_reads_the_constants_and_holds_no_copy_of_its_own(
    tmp_path: Path,
) -> None:
    """A line is found by what the constants say at that moment: another value finds
    another line, and the line the first value found is no longer one."""
    prefix, marker = _constant(PREFIX_NAME), _constant(MARKER_NAME)
    other = f"other-{uuid.uuid4().hex}"
    real, changed = f"{prefix} one {marker}", f"{prefix} two {other}"
    log = f"{real}\n{changed}\n"

    assert _lines_found(tmp_path, log) == [real]
    assert _lines_found(tmp_path, log, f"{MARKER_NAME}={other}") == [changed]
    assert _lines_found(tmp_path, log, f"{PREFIX_NAME}={other}") == []


# ---------------------------------------------------------------------------
# the output reaches the person as the CLI writes it
# ---------------------------------------------------------------------------

# A stand-in for `devcontainer` that prints a line, waits until the case releases it
# through a FIFO, then goes on as the kit's stand-in does.
_HOLD_UNTIL_RELEASED = """#!{interpreter}
import os
import sys

if sys.argv[1:2] == ["up"]:
    print({first!r}, file=sys.stderr, flush=True)
    with open({fifo!r}, "rb") as release:
        release.read()
os.execv({stand_in!r}, [{stand_in!r}, *sys.argv[1:]])
"""


def _hold_until_released(build: Build, first: str, fifo: Path) -> Path:
    """A folder whose `devcontainer` prints `first`, then holds `up` until something is
    written to `fifo`, and passes every other call on."""
    folder = build.tmp_path / "hold-bin"
    folder.mkdir()
    holder = folder / "devcontainer"
    holder.write_text(
        _HOLD_UNTIL_RELEASED.format(
            interpreter=sys.executable,
            first=first,
            fifo=str(fifo),
            stand_in=str(build.kit.devcontainer.executable),
        ),
        encoding="utf-8",
    )
    holder.chmod(0o755)
    return folder


def _release(fifo: Path) -> None:
    """Let the held `devcontainer` go on. The FIFO is opened for reading and writing, so
    the open does not wait for the reader."""
    descriptor = os.open(fifo, os.O_RDWR)
    try:
        os.write(descriptor, b"go")
    finally:
        os.close(descriptor)


def test_a_line_of_the_build_log_reaches_the_person_before_the_build_has_ended(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    first, second = f"first-{uuid.uuid4().hex}", f"second-{uuid.uuid4().hex}"
    _prints(build, Log(stderr=f"{second}\n"))
    fifo = tmp_path / "release"
    os.mkfifo(fifo)

    with build_in_its_own_group(
        build, _hold_until_released(build, first, fifo)
    ) as process:
        seen = read_until(process, first, "the first line of the build log")
        assert second not in seen, "the CLI has not printed its second line yet"
        _release(fifo)
        rest, _ = process.communicate(timeout=command_timeout())

    assert process.returncode == 0, rest.decode()[-600:]
    printed = seen + rest.decode()
    assert printed.index(first) < printed.index(second)


@pytest.mark.parametrize("outcome", ["finishes", "is refused", "fails"])
def test_a_build_leaves_none_of_its_relay_files_behind(
    tmp_path: Path, outcome: str
) -> None:
    build = Build(tmp_path)
    if outcome == "is refused":
        _prints(build, _in_the_middle(_warning(_version()), _noise())[0])
    if outcome == "fails":
        _prints(build, Log(stderr="failed\n"), returncode=1)
    temporary = tmp_path / "temporary"
    temporary.mkdir()

    done = _make(build, TMPDIR=str(temporary))

    assert (done.returncode == 0) == (outcome == "finishes"), done.stderr[-600:]
    assert sorted(path.name for path in temporary.glob(RELAY_FOLDERS)) == []


def test_an_interrupted_build_leaves_none_of_its_relay_files_behind(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    first = f"first-{uuid.uuid4().hex}"
    fifo = tmp_path / "release"
    os.mkfifo(fifo)
    temporary = tmp_path / "temporary"
    temporary.mkdir()

    with build_in_its_own_group(
        build,
        _hold_until_released(build, first, fifo),
        env={"TMPDIR": str(temporary)},
    ) as process:
        read_until(process, first, "the first line of the build log")
        assert sorted(path.name for path in temporary.glob(RELAY_FOLDERS)) != [], (
            "the relay of a running build keeps its files in a folder of its own"
        )
        os.killpg(process.pid, signal.SIGINT)
        process.communicate(timeout=command_timeout())

    assert process.returncode != 0
    assert sorted(path.name for path in temporary.glob(RELAY_FOLDERS)) == []


# ---------------------------------------------------------------------------
# what the refusal leaves, and what it says to do
# ---------------------------------------------------------------------------


def test_the_refusal_names_what_the_build_made_and_removes_none_of_it(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _the_build_made_a_container(build)
    log, _ = _in_the_middle(_warning(_version()), _noise())
    _prints(build, log)

    done = _make(build)

    message = _refused(done)
    assert CONTAINER_NAME in message, "the container the build made is named"
    assert IMAGE in message, "and so is the image it runs"
    removals = [
        call.line
        for _, call in build.kit.timeline()
        if call.argv[:1] in (("rm",), ("rmi",)) or call.argv[:2] == ("volume", "rm")
    ]
    assert removals == [], "nothing the build made is removed for the person"


def test_the_command_the_refusal_advises_replaces_the_build_and_checks_again(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    _the_build_made_a_container(build)
    log, _ = _in_the_middle(_warning(_version()), _noise())
    _prints(build, log, until=("up",))

    refused = _make(build)
    message = _refused(refused)

    replace_both = f"Replace both with: make rebuild-no-cache PROFILE={PROFILE}"
    assert replace_both in refused.stdout, (
        "the line the run ends with names the command the refusal advises"
    )
    assert f"make rebuild PROFILE={PROFILE}" not in refused.stdout
    advised = _COMMAND.findall(message)
    assert ("rebuild-no-cache", PROFILE) in advised
    assert ("clean", PROFILE) in advised
    named = {target for _, target in _named_targets(message)}
    assert {"rebuild-no-cache", "clean"} <= named <= _defined_targets()

    plain = _make(build)
    assert plain.returncode != 0
    assert "already exists on this engine" in plain.stderr, (
        "a build is refused while the container the refused one made is there"
    )

    # The engine holds the container until the teardown removes it, and holds the one
    # the second `up` makes once that has run. It is told apart from the first `up` by
    # the flag the advice adds.
    build.kit.docker.answer("ps", "-aq", after=("docker", "rm", "-f"))
    build.kit.docker.answer(
        "ps",
        "-aq",
        stdout=f"{BUILT_CONTAINER}\n",
        after=("devcontainer", "up", "--build-no-cache"),
    )
    a_container(build)
    replaced = _make(build, "rebuild-no-cache")

    assert replaced.returncode == 0, replaced.stderr[-800:]
    ups = [
        call.line for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ]
    assert len(ups) == 2
    assert "--build-no-cache" not in ups[0] and "--build-no-cache" in ups[1], (
        "the second build ignores the cache, so the layer that installed the "
        "interpreter runs again and the feature verifies it or says it did not"
    )
