"""A build whose image holds an interpreter nothing verified is refused.

The Python feature verifies Python 3.14 and later only with cosign, which needs a file
python.org does not publish, so it installs such an interpreter anyway and prints a
warning line. The devcontainer CLI exits 0, so the build used to go on and produce the
image. `rd_devcontainer_up`, the one function every build runs `devcontainer up`
through, now relays what the CLI prints as it prints it and refuses a build whose log
holds that line. The image is kept on a line the feature verifies with GPG, so no build
prints the line today, and the refusal is what stops one if the version of the feature
names a later line or the feature changes.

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
import shutil
import signal
import subprocess
import sys
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest
from build_support import (
    BUILT_CONTAINER,
    PROFILE,
    WORKSPACE_VOLUME,
    Build,
    command_status,
    engine_changes,
    lib_constant,
)
from devcontainer_config import tool_ref
from docker_stub import command_timeout, run
from held_build_support import (
    RELEASE_VARIABLE,
    a_release,
    build_in_its_own_group,
    ends_within_the_deadline,
    group_of_its_own,
    read_until_all,
)
from markdown_blocks import collapse
from python_version_support import FIRST_LINE_THE_FEATURE_CANNOT_VERIFY
from test_container_lifecycle import (
    CONTAINER_NAME,
    IMAGE,
    IMAGE_FORMAT,
    NAME_FORMAT,
    a_container,
)
from test_docs_bundles_and_tool_ref import _anchor_of, _item_starting, _section, _text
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


def _warning(version: str) -> str:
    """The line the feature prints when it installs `version` without verifying it."""
    prefix, marker = lib_constant(PREFIX_NAME), lib_constant(MARKER_NAME)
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
    quoting = [line for line in message.split("\n") if quoted in line]
    assert quoting == [f"    {quoted}"], (
        "the refusal quotes the line the feature printed, once, as it was printed "
        "and without the carriage return that ended it"
    )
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


# The lines of real builds that the Python feature printed, in the logs of the image
# builds of the repository's integration jobs, when it installed an interpreter without
# verifying it. Each file is named by the release it installed, and each line keeps the
# step and the second BuildKit's plain progress put before it and loses the timestamp
# the CI job added. They are the one place a case holds the feature's own words, so that
# the two constants of `lib.sh` are held to what a real build prints and not only to
# what the cases above construct from them. The folder is the list: a log added to it is
# used by every case below, and `test_latest_versions.py` holds the first unverifiable
# line to the same logs.
_REAL_LOG_PREFIX = "python-feature-unverified-install-"
_REAL_LOG_RELEASES = sorted(
    path.name.removeprefix(_REAL_LOG_PREFIX).removesuffix(".txt")
    for path in (_ROOT / "tests" / "data").glob(f"{_REAL_LOG_PREFIX}*.txt")
)
_BUILDKIT_PREFIX = re.compile(r"#\d+ \d+\.\d+ ")


def _real_log(release: str) -> tuple[str, str]:
    """The log of the real build that installed `release`, and the one line of it that
    says the interpreter was installed without verification."""
    path = _ROOT / "tests" / "data" / f"{_REAL_LOG_PREFIX}{release}.txt"
    text = path.read_text(encoding="utf-8")
    warned = [line for line in text.splitlines() if "WARNING:" in line]
    assert len(warned) == 1, f"the real log holds {len(warned)} lines that warn"
    assert all(_BUILDKIT_PREFIX.match(line) for line in text.splitlines()), (
        "every line of the real log keeps the prefix BuildKit gave it"
    )
    return text, warned[0]


@pytest.mark.parametrize("release", _REAL_LOG_RELEASES)
def test_the_constants_find_the_one_line_a_real_build_printed(
    tmp_path: Path, release: str
) -> None:
    text, warned = _real_log(release)

    assert _lines_found(tmp_path, text) == [warned], (
        "the other lines of a real build that mention cosign are not the warning"
    )


@pytest.mark.parametrize("release", _REAL_LOG_RELEASES)
def test_a_real_build_log_is_refused_quoting_its_line_and_printed_in_full(
    tmp_path: Path, release: str
) -> None:
    text, warned = _real_log(release)
    build = Build(tmp_path)
    _prints(build, Log(stderr=text))

    done = _make(build)

    message = _refused(done)
    assert [line for line in message.split("\n") if warned in line] == [f"    {warned}"]
    assert text in done.stderr, "what the CLI wrote was not changed"


def _line_to_leave_alone(kind: str) -> str:
    """A line near the warning that the check must not count, by what it lacks."""
    prefix, marker = lib_constant(PREFIX_NAME), lib_constant(MARKER_NAME)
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


def _failed(done: subprocess.CompletedProcess[str], status: int) -> str:
    """What the failure of a CLI that exited `status` says, without the colors."""
    assert command_status(done) == 1, done.stderr[-600:]
    heading = f"The devcontainer build failed (exit {status})"
    assert heading in done.stderr, done.stderr[-600:]
    return re.sub(r"\x1b\[[0-9;]*m", "", done.stderr.split(heading, 1)[1])


def test_a_failure_says_how_the_streams_are_ordered_and_not_that_the_summary_is_last(
    tmp_path: Path,
) -> None:
    build = Build(tmp_path)
    status = uuid.uuid4().int % 100 + 3
    _prints(build, Log(stderr=f"{uuid.uuid4().hex}\n"), returncode=status)

    said = _failed(_make(build), status)

    assert "last line above" not in said, "the order between the streams is not kept"
    assert "the order between the two streams is not kept" in said
    assert f"Fix it, then: make rebuild PROFILE={PROFILE}" in said, (
        "a failure whose log holds no warning is worded as it always was"
    )
    assert "Python feature" not in said, "and has no note about the interpreter"


def test_a_failure_after_the_feature_warned_is_noted_and_names_the_uncached_build(
    tmp_path: Path,
) -> None:
    """The commonest failure is a postCreate command, after the layer that installed the
    interpreter was built and cached. The person fixes it and builds again, and a
    build that reuses the cache prints no warning, so the failure says what to run."""
    build = Build(tmp_path)
    status = uuid.uuid4().int % 100 + 3
    line = _warning(_version())
    log, _ = _in_the_middle(line, _noise())
    _prints(build, log, returncode=status)
    # The container the CLI made before its postCreate step failed.
    build.kit.docker.answer(
        "ps",
        "-aq",
        stdout=f"{BUILT_CONTAINER}\n",
        after=("docker", "volume", "create", WORKSPACE_VOLUME),
    )

    done = _make(build)

    said = _failed(done, status)
    assert HEADING not in done.stderr, "the failure is the CLI's and is not reworded"
    assert [text for text in said.split("\n") if line in text] == [f"    {line}"], (
        "the note quotes the line the feature printed"
    )
    assert f"make rebuild-no-cache PROFILE={PROFILE}" in said
    assert f"make rebuild PROFILE={PROFILE}" not in said, (
        "no remedy of the failure names a rebuild that can reuse the cached layer"
    )
    assert (
        f"Replace both with: make rebuild-no-cache PROFILE={PROFILE}" in done.stdout
    ), "the line the run ends with agrees"
    assert f"make rebuild PROFILE={PROFILE}" not in done.stdout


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
    assert _copies(lib_constant(name)) == {"lib.sh": 1}, (
        f"{name} is spelled out outside its constant"
    )


def _copies(text: str) -> dict[str, int]:
    """How many times each script of a build spells `text`, in the scripts that spell
    it at all, ignoring case, spacing and the breaks of a wrapped comment."""
    wanted = collapse(text).lower()
    scripts = sorted(_REMOTE_DOCKER.glob("*.sh")) + [_ROOT / "Makefile"]
    return {
        path.name: _flattened(path).count(wanted)
        for path in scripts
        if wanted in _flattened(path)
    }


# The sentences the messages about a warned build say, each kept in a constant of
# `lib.sh` so that the refusal and the failure cannot drift apart: why a build that
# reuses the cache is not enough, why building again cannot verify an interpreter of the
# first line the feature cannot verify or a later one, and, for what builds the image,
# what has to change and when to build again. A profile that pins no `tool_ref` is built
# from this checkout's `.devcontainer`, and one that sets a `tool_ref` from the
# `.devcontainer` of that release, which a change to this checkout does not reach.
HAZARD_NAME = "RD_CACHED_LAYER_HAZARD"
LINES_NAME = "RD_UNVERIFIABLE_LINES"
FIRST_RELEASE_NAME = "RD_FIRST_RELEASE_WITH_THE_PIN"
_FIXES = {
    "this checkout": ("RD_REMEDY_IN_THE_CHECKOUT", "RD_CONDITION_IN_THE_CHECKOUT"),
    "a tool_ref": ("RD_REMEDY_IN_THE_TOOL_REF", "RD_CONDITION_IN_THE_TOOL_REF"),
}
_SHARED_SENTENCES = [
    HAZARD_NAME,
    LINES_NAME,
    *(name for fix in _FIXES.values() for name in fix),
]
_OUTCOMES = ["is refused", "fails"]

# The first line the feature cannot verify, as the messages and the page write it.
FIRST_UNVERIFIABLE = ".".join(map(str, FIRST_LINE_THE_FEATURE_CANNOT_VERIFY))

# What the sentence on the lines the feature cannot verify says. The page says it in the
# same words.
LINES_SAID = (
    f"The feature verifies Python {FIRST_UNVERIFIABLE} and later only with cosign, and "
    "for that it asks python.org for a certificate file, a .pem, that python.org has "
    "not published for any release that was checked, so it cannot verify one and "
    "building again changes nothing."
)

# What the messages said before the image was pinned below that line, each of which is
# now false: that a build again verifies the interpreter, that the failure is a fetch
# that can be retried, that the log says why, and that the line of `.python-version`
# is what the image installs.
_STALE_IN_A_MESSAGE = [
    "which it fetches from a release host while the image builds",
    "on a rate limit or an outage",
    "is newer than its signature",
    "fetches cosign again",
    "says why cosign was not used",
    "not published or not reachable",
    "until they are",
    ".python-version",
]


def _build_of(tmp_path: Path, case: str) -> Build:
    """A build of a profile that pins no `tool_ref`, or of one that pins the oldest
    release a profile may, which holds the Python feature at `latest`."""
    if case == "this checkout":
        return Build(tmp_path)
    return Build(tmp_path, tool_ref=tool_ref.FLOOR)


def _said(build: Build, outcome: str) -> str:
    """What the message about a build whose log holds the warning says, as one line of
    text: the refusal when the CLI exits 0, and the CLI's failure when it does not."""
    log, _ = _in_the_middle(_warning(_version()), _noise())
    if outcome == "is refused":
        _prints(build, log)
        return collapse(_refused(_make(build)))
    status = uuid.uuid4().int % 100 + 3
    _prints(build, log, returncode=status)
    return collapse(_failed(_make(build), status))


@pytest.mark.parametrize("name", _SHARED_SENTENCES)
def test_a_sentence_both_messages_say_is_spelled_once(name: str) -> None:
    """The release a sentence names is written once, in its own constant, so the
    sentence is looked for with that constant's reference where its text has the
    release."""
    release = lib_constant(FIRST_RELEASE_NAME)
    sentence = lib_constant(name).replace(release, "${" + FIRST_RELEASE_NAME + "}")

    assert _copies(sentence) == {"lib.sh": 1}, (
        "the refusal and the failure refer to one sentence and do not each hold a copy"
    )


@pytest.mark.parametrize("case", _FIXES)
@pytest.mark.parametrize("outcome", _OUTCOMES)
@pytest.mark.parametrize("name", [HAZARD_NAME, LINES_NAME])
def test_each_message_about_a_warned_build_says_what_to_know_before_building_again(
    tmp_path: Path, outcome: str, name: str, case: str
) -> None:
    said = _said(_build_of(tmp_path, case), outcome)

    assert said.count(collapse(lib_constant(name))) == 1, (
        "the message says the sentence once"
    )


@pytest.mark.parametrize("case", _FIXES)
@pytest.mark.parametrize("outcome", _OUTCOMES)
def test_a_message_about_a_warned_build_gives_the_fix_for_what_builds_the_image(
    tmp_path: Path, outcome: str, case: str
) -> None:
    """A profile that sets a `tool_ref` is not built from this checkout, so it is told
    to point the `tool_ref` at a release, and one that sets none is told to change the
    file of this checkout. Neither is told the other's."""
    said = _said(_build_of(tmp_path, case), outcome)
    own = _FIXES[case]
    other = next(fix for name, fix in _FIXES.items() if name != case)

    assert [name for name in own if said.count(collapse(lib_constant(name))) != 1] == []
    assert [name for name in other if collapse(lib_constant(name)) in said] == []


@pytest.mark.parametrize("case", _FIXES)
@pytest.mark.parametrize("outcome", _OUTCOMES)
def test_a_message_says_when_to_build_again_in_the_terms_of_what_builds_the_image(
    tmp_path: Path, outcome: str, case: str
) -> None:
    said = _said(_build_of(tmp_path, case), outcome)
    condition = collapse(lib_constant(_FIXES[case][1]))

    if outcome == "is refused":
        assert f"Once {condition}, build again without the cache:" in said
    else:
        assert f"build again without the cache once {condition}:" in said


def test_the_sentence_on_unverifiable_lines_says_why_a_rebuild_cures_nothing() -> None:
    said = collapse(lib_constant(LINES_NAME))

    assert said == LINES_SAID
    for stale in _STALE_IN_A_MESSAGE:
        assert stale not in said, f"the sentence still says: {stale}"


def test_the_remedy_for_a_checkout_build_names_the_file_to_change() -> None:
    remedy = collapse(lib_constant(_FIXES["this checkout"][0]))
    condition = collapse(lib_constant(_FIXES["this checkout"][1]))

    for wanted in (
        "The version of the Python feature in .devcontainer/devcontainer.json "
        f"has to name a line below {FIRST_UNVERIFIABLE}",
        "which the feature verifies with GPG and ends the build when that fails",
        "python.org or the feature changed",
    ):
        assert wanted in remedy, f"the remedy does not say: {wanted}"
    assert "tool_ref" not in remedy, "this profile has none to point at a release"
    assert (
        condition
        == "the version of the Python feature names a line the feature verifies"
    )
    for stale in _STALE_IN_A_MESSAGE:
        assert stale not in remedy, f"the remedy still says: {stale}"


def test_the_remedy_for_a_tool_ref_build_names_the_release_to_point_it_at() -> None:
    remedy = collapse(lib_constant(_FIXES["a tool_ref"][0]))
    condition = collapse(lib_constant(_FIXES["a tool_ref"][1]))
    first = lib_constant(FIRST_RELEASE_NAME)

    for wanted in (
        "This profile sets tool_ref, so the image is built from the .devcontainer of "
        "that release and not from this checkout's",
        "a change to this checkout's .devcontainer/devcontainer.json does not reach it",
        "Point tool_ref at a release whose Python feature version names a line below "
        f"{FIRST_UNVERIFIABLE}: {first} is the first, and a later release does too",
        "python.org or the feature changed",
    ):
        assert wanted in remedy, f"the remedy does not say: {wanted}"
    assert "has to name a line" not in remedy, "it is not the remedy of a checkout"
    assert condition == "tool_ref names a release that carries the pin"
    for stale in _STALE_IN_A_MESSAGE:
        assert stale not in remedy, f"the remedy still says: {stale}"


@pytest.mark.parametrize("case", _FIXES)
@pytest.mark.parametrize("outcome", _OUTCOMES)
def test_no_message_about_a_warned_build_says_what_the_pin_made_false(
    tmp_path: Path, outcome: str, case: str
) -> None:
    said = _said(_build_of(tmp_path, case), outcome)

    assert [stale for stale in _STALE_IN_A_MESSAGE if stale in said] == []


@pytest.mark.parametrize("case", _FIXES)
@pytest.mark.parametrize("outcome", _OUTCOMES)
def test_a_message_about_a_warned_build_says_what_to_set_before_it_says_to_build_again(
    tmp_path: Path, outcome: str, case: str
) -> None:
    """Building again verifies nothing until what builds the image is right, so the
    sentence that says what to change comes before the command that builds again, and
    before the removal of everything in the refusal."""
    said = _said(_build_of(tmp_path, case), outcome)

    remedy = collapse(lib_constant(_FIXES[case][0]))
    uncached = f"make rebuild-no-cache PROFILE={PROFILE}"
    after_it = said.index(remedy) + len(remedy)
    assert uncached in said[after_it:], (
        "the command that builds again comes after what to set, and not only before "
        "it, as the one a failed postCreate command names does"
    )
    if outcome == "is refused":
        assert said.index(uncached, after_it) < said.index(
            f"make clean PROFILE={PROFILE}"
        ), "and the removal of all of it comes last"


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
    prefix, marker = lib_constant(PREFIX_NAME), lib_constant(MARKER_NAME)
    other = f"other-{uuid.uuid4().hex}"
    real, changed = f"{prefix} one {marker}", f"{prefix} two {other}"
    log = f"{real}\n{changed}\n"

    assert _lines_found(tmp_path, log) == [real]
    assert _lines_found(tmp_path, log, f"{MARKER_NAME}={other}") == [changed]
    assert _lines_found(tmp_path, log, f"{PREFIX_NAME}={other}") == []


# ---------------------------------------------------------------------------
# the output reaches the person as the CLI writes it
# ---------------------------------------------------------------------------

# A stand-in for `devcontainer` that prints a line on each stream, waits until the case
# lets it go, then goes on as the kit's stand-in does. The case lets it go by closing
# the write end of a pipe it made before the build started
# (`held_build_support.a_release`), and the stand-in reads the descriptor of the read
# end, which the environment names, until the end of the file. The pipe exists from the
# start, so a release that comes before the stand-in reads is still there for it.
_HOLD_UNTIL_RELEASED = """#!{interpreter}
import os
import sys

if sys.argv[1:2] == ["up"]:
    print({first!r}, file=sys.stderr, flush=True)
    print({first_out!r}, flush=True)
    release = int(os.environ[{variable!r}])
    while os.read(release, 4096):
        pass
    os.close(release)
os.execv({stand_in!r}, [{stand_in!r}, *sys.argv[1:]])
"""


def _hold_until_released(build: Build, first: str, first_out: str) -> Path:
    """A folder whose `devcontainer` prints `first` on stderr and `first_out` on stdout,
    then holds `up` until the write end of the pipe `a_release` made is closed, and
    passes every other call on."""
    folder = build.tmp_path / "hold-bin"
    folder.mkdir()
    holder = folder / "devcontainer"
    holder.write_text(
        _HOLD_UNTIL_RELEASED.format(
            interpreter=sys.executable,
            first=first,
            first_out=first_out,
            variable=RELEASE_VARIABLE,
            stand_in=str(build.kit.devcontainer.executable),
        ),
        encoding="utf-8",
    )
    holder.chmod(0o755)
    return folder


def test_a_line_of_the_build_log_reaches_the_person_before_the_build_has_ended(
    tmp_path: Path,
) -> None:
    """A line on each stream is read from the build's output while the CLI is still
    held, so neither relay keeps its stream until the CLI exits."""
    build = Build(tmp_path)
    first, first_out = f"first-{uuid.uuid4().hex}", f"first-out-{uuid.uuid4().hex}"
    second = f"second-{uuid.uuid4().hex}"
    _prints(build, Log(stderr=f"{second}\n"))

    with (
        a_release() as release,
        build_in_its_own_group(
            build,
            _hold_until_released(build, first, first_out),
            env=release.environment,
            pass_fds=release.pass_fds,
        ) as process,
    ):
        release.started()
        seen = read_until_all(
            process, [first, first_out], "the first line of each stream of the log"
        )
        assert second not in seen, "the CLI has not printed its second line yet"
        release.release()
        output = ends_within_the_deadline(
            process, "the end of the release pipe, which the case ends by closing it"
        )

    rest = output.decode()
    assert process.returncode == 0, rest[-600:]
    printed = seen + rest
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
    first, first_out = f"first-{uuid.uuid4().hex}", f"first-out-{uuid.uuid4().hex}"
    temporary = tmp_path / "temporary"
    temporary.mkdir()

    with (
        a_release() as release,
        build_in_its_own_group(
            build,
            _hold_until_released(build, first, first_out),
            env={"TMPDIR": str(temporary), **release.environment},
            pass_fds=release.pass_fds,
        ) as process,
    ):
        release.started()
        read_until_all(
            process, [first, first_out], "the first line of each stream of the log"
        )
        assert sorted(path.name for path in temporary.glob(RELAY_FOLDERS)) != [], (
            "the relay of a running build keeps its files in a folder of its own"
        )
        os.killpg(process.pid, signal.SIGINT)
        ends_within_the_deadline(
            process,
            "a process of the build's group that still holds its output after the "
            "interrupt: a relay of the CLI's output outlived the CLI",
        )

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
    assert ("build-no-cache", PROFILE) in advised
    named = {target for _, target in _named_targets(message)}
    assert {"rebuild-no-cache", "clean", "build-no-cache"} <= named
    assert named <= _defined_targets()

    said = collapse(message)
    assert (
        f"make build PROFILE={PROFILE} is refused while that container is there" in said
    ), "the plain build is said to be refused, which is what the person meets first"
    assert "can reuse the cache too, so use the command above" in said, (
        "and the rebuild that refusal advises is said to share the hazard"
    )

    plain = _make(build)
    assert plain.returncode != 0
    assert "already exists on this engine" in plain.stderr, (
        "a build is refused while the container the refused one made is there"
    )

    _the_engine_holds_the_container_until_it_is_removed(build)
    replaced = _make(build, "rebuild-no-cache")

    assert replaced.returncode == 0, replaced.stderr[-800:]
    ups = _ups(build)
    assert len(ups) == 2
    assert "--build-no-cache" not in ups[0] and "--build-no-cache" in ups[1], (
        "the second build ignores the cache, so the layer that installed the "
        "interpreter runs again and the feature verifies it or says it did not"
    )


def test_the_clean_the_refusal_names_is_followed_by_a_build_that_ignores_the_cache(
    tmp_path: Path,
) -> None:
    """`make clean` removes the container, the volumes and the image and not the build
    cache, so the next plain `make build` can reuse the layer that installed the
    interpreter and print no warning. The refusal says what to run after it."""
    build = Build(tmp_path)
    _the_build_made_a_container(build)
    log, _ = _in_the_middle(_warning(_version()), _noise())
    _prints(build, log, until=("up",))
    message = _refused(_make(build))

    after_clean = (
        f"the next build after it must be: make build-no-cache PROFILE={PROFILE}"
    )
    said = collapse(message)
    assert f"make clean PROFILE={PROFILE}" in said
    assert after_clean in said, "the refusal says what to run after the clean"
    assert said.index(f"make clean PROFILE={PROFILE}") < said.index(after_clean), (
        "the advice for the build that follows is given with the clean it follows"
    )

    _the_engine_holds_the_container_until_it_is_removed(build)
    cleaned = _make(build, "clean")
    assert cleaned.returncode == 0, cleaned.stderr[-800:]
    built = _make(build, "build-no-cache")

    assert built.returncode == 0, built.stderr[-800:]
    ups = _ups(build)
    assert len(ups) == 2
    assert "--build-no-cache" not in ups[0] and "--build-no-cache" in ups[1], (
        "the build the advice names ignores the cache"
    )


def _the_engine_holds_the_container_until_it_is_removed(build: Build) -> None:
    """Answer as an engine does after a refused build: it holds the container until the
    teardown removes it, and holds the one the next `up` makes once that has run. The
    next `up` is told apart from the first by the flag the advice adds."""
    build.kit.docker.answer("ps", "-aq", after=("docker", "rm", "-f"))
    build.kit.docker.answer(
        "ps",
        "-aq",
        stdout=f"{BUILT_CONTAINER}\n",
        after=("devcontainer", "up", "--build-no-cache"),
    )
    a_container(build)


def _ups(build: Build) -> list[str]:
    """The line of every `devcontainer up` the build made, in order."""
    return [
        call.line for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ]


_NOT_SAID = "The engine did not say which container and image this run made"
_NOT_HELD = f"The engine holds no container of profile '{PROFILE}'"


@pytest.mark.parametrize(
    ("what", "said", "other"),
    [
        (
            "does not answer",
            f"{_NOT_SAID}: make status lists them.",
            _NOT_HELD,
        ),
        (
            "holds no container",
            f"{_NOT_HELD}, although the CLI exited 0. make status lists what it holds.",
            _NOT_SAID,
        ),
    ],
)
def test_the_refusal_says_what_the_engine_did_when_it_was_asked_what_the_build_made(
    tmp_path: Path, what: str, said: str, other: str
) -> None:
    build = Build(tmp_path)
    line = _warning(_version())
    log, _ = _in_the_middle(line, _noise())
    _prints(build, log)
    if what == "does not answer":
        build.kit.docker.answer(
            "ps",
            "-aq",
            stderr="the engine is not reachable\n",
            returncode=1,
            after=("devcontainer", "up"),
        )
    else:
        build.kit.docker.answer("ps", "-aq", after=("devcontainer", "up"))

    message = _refused(_make(build))

    assert [text for text in message.split("\n") if line in text] == [f"    {line}"]
    assert said in collapse(message)
    assert other not in message, "only the sentence that is true of this engine is said"


# ---------------------------------------------------------------------------
# a machine without a tool the relay is made of
# ---------------------------------------------------------------------------

# The tools the relay of a build is made of, and the package that installs each: the
# build says so before it starts the CLI when one is missing, and not after the CLI has
# run or by waiting for ever on a FIFO nothing reads.
RELAY_PACKAGES = {
    "tee": "coreutils",
    "mkfifo": "coreutils",
    "mktemp": "coreutils",
    "awk": "gawk",
}


def _how_to_install(package: str) -> str:
    """What a person who lacks one of the tools is told, true on both systems: macOS
    ships all four in `/usr/bin` and none in `/bin`, so a missing one there is a path
    that lost `/usr/bin`, and Homebrew's coreutils installs them under other names
    (`gtee`), so it is not the advice; on Linux and WSL the package is the one that
    holds the tool."""
    return (
        "macOS ships it, so a missing one there means PATH has lost /usr/bin; "
        f"on Linux and WSL, install {package}: sudo apt-get install -y {package}."
    )


def _a_cli_that_notes_it_was_started(folder: Path) -> tuple[Path, Path]:
    """A stand-in for the CLI, and the file it writes when it is started."""
    started = folder / "started"
    cli = folder / "cli"
    cli.write_text(
        f"#!{sys.executable}\n"
        "from pathlib import Path\n"
        f"Path({str(started)!r}).write_text('started')\n",
        encoding="utf-8",
    )
    cli.chmod(0o755)
    return cli, started


@pytest.mark.parametrize(("tool", "package"), RELAY_PACKAGES.items())
def test_a_build_without_a_tool_of_its_relay_says_so_before_it_starts_the_cli(
    tmp_path: Path, tool: str, package: str
) -> None:
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in RELAY_PACKAGES:
        if name != tool:
            found = shutil.which(name)
            assert found, f"this machine has no {name} to put on the path of the case"
            (tools / name).symlink_to(found)
    cli, started = _a_cli_that_notes_it_was_started(tmp_path)
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    bash = shutil.which("bash")
    assert bash, "this machine has no bash"
    argv = [
        bash,
        "-c",
        '. "$1"; shift; rd_devcontainer_up "$@"',
        "bash",
        str(_LIB),
        str(cli),
        "true",
        "--workspace-folder",
        str(tmp_path),
    ]

    with group_of_its_own(
        argv, {"PATH": str(tools), "TMPDIR": str(temporary)}, tmp_path
    ) as process:
        try:
            output, _ = process.communicate(timeout=command_timeout())
        except subprocess.TimeoutExpired:
            pytest.fail(
                f"without {tool} the build did not end: it waits for a relay that is "
                "not there instead of saying that the tool is missing"
            )

    said = output.decode()
    assert process.returncode == 1, said
    assert f"'{tool}' is required but not installed" in said
    assert "Python feature" in said, "and the message says what the tool is for"
    assert _how_to_install(package) in said, "and what to do about it"
    assert "brew install" not in said, "no advice that does not give the tool its name"
    assert not started.exists(), "the CLI is not started"
    assert sorted(path.name for path in temporary.glob(RELAY_FOLDERS)) == []


# ---------------------------------------------------------------------------
# a build that is not told what builds its image
# ---------------------------------------------------------------------------


def _up_told(
    tmp_path: Path, value: str | None
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    """`rd_devcontainer_up` run over a stand-in CLI that notes it was started, with
    TOOL_REF set to `value`, or not set at all for None. Returns what it printed, the
    file the CLI writes when started and the folder the relay would have been made
    in."""
    cli, started = _a_cli_that_notes_it_was_started(tmp_path)
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    environment = {"PATH": os.environ["PATH"], "TMPDIR": str(temporary)}
    if value is not None:
        environment["TOOL_REF"] = value
    done = run(
        [
            "bash",
            "-c",
            '. "$1"; shift; rd_devcontainer_up "$@"',
            "bash",
            str(_LIB),
            str(cli),
            "true",
            "--workspace-folder",
            str(tmp_path),
        ],
        environment,
        cwd=tmp_path,
    )
    return done, started, temporary


def test_a_build_that_is_not_told_its_tool_ref_fails_before_it_starts_the_cli(
    tmp_path: Path,
) -> None:
    """The remedy of a refused interpreter depends on whether a profile sets a
    `tool_ref`, which make says by giving TOOL_REF, empty for a profile that sets none.
    A build that was not given it is not read as one that sets none."""
    done, started, temporary = _up_told(tmp_path, None)

    assert done.returncode == 1, done.stderr
    said = collapse(done.stderr)
    assert "TOOL_REF is not set" in said
    assert "make build PROFILE=<name>" in said, "and it says where a build starts"
    assert "unbound variable" not in said
    assert not started.exists(), "the CLI is not started"
    assert sorted(path.name for path in temporary.glob(RELAY_FOLDERS)) == []


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("", id="a profile that sets none"),
        pytest.param(tool_ref.FLOOR, id="a release"),
    ],
)
def test_a_build_that_is_told_its_tool_ref_starts_the_cli(
    tmp_path: Path, value: str
) -> None:
    done, started, _ = _up_told(tmp_path, value)

    assert done.returncode == 0, done.stderr
    assert started.exists(), "the CLI is started, whether the value is empty or not"


def test_no_script_of_a_build_gives_tool_ref_a_default() -> None:
    """A default would read a build that was not told as one that sets no `tool_ref`."""
    given = [
        path.name
        for path in sorted(_REMOTE_DOCKER.glob("*.sh"))
        if re.search(r"\$\{TOOL_REF:?[-=]", path.read_text(encoding="utf-8"))
    ]

    assert given == []


def _a_host_without(
    build: Build, tool: str, target: str
) -> tuple[list[str], dict[str, str]]:
    """`make <target>` over the checkout, on a host that has no `tool`.

    The stand-ins stay first on PATH. Behind them is one folder of links to every other
    command this machine's PATH holds, the first of a name winning as on a PATH, so
    nothing but `tool` is missing and no real one can be reached.
    """
    argv, environment = build.invocation(target)
    system = os.environ["PATH"]
    assert environment["PATH"].endswith(system)
    ahead = environment["PATH"].removesuffix(system)
    host = build.tmp_path / f"host-without-{tool}"
    host.mkdir()
    for directory in filter(None, system.split(os.pathsep)):
        if not os.path.isdir(directory):
            continue
        for entry in os.scandir(directory):
            if (
                entry.name != tool
                and not (host / entry.name).is_symlink()
                and os.path.isfile(entry.path)
                and os.access(entry.path, os.X_OK)
            ):
                (host / entry.name).symlink_to(entry.path)
    environment["PATH"] = f"{ahead}{host}"
    return argv, environment


@pytest.mark.parametrize("target", ["rebuild", "rebuild-no-cache"])
@pytest.mark.parametrize("tool", ["tee", "mkfifo"])
def test_a_rebuild_on_a_host_without_a_tool_of_the_relay_removes_nothing(
    tmp_path: Path, target: str, tool: str
) -> None:
    """Everything a build needs is checked before the first thing is removed, so a
    host that cannot relay the CLI's output is told so while the container, its
    volume and its image are still there."""
    build = Build(tmp_path)
    a_container(build)
    argv, environment = _a_host_without(build, tool, target)

    done = run(argv, environment, cwd=build.root)

    assert command_status(done) == 1, done.stderr[-600:]
    assert f"'{tool}' is required but not installed" in done.stderr
    assert engine_changes(build.kit) == [], (
        "no container, volume or image was removed, and nothing was made"
    )
    assert [
        call for call in build.kit.devcontainer.calls() if call.argv[:1] == ("up",)
    ] == [], "and the CLI was not started"


# ---------------------------------------------------------------------------
# what the documentation says
# ---------------------------------------------------------------------------

_DOCUMENT = "docs/devcontainer.md"
_SECTION = "### A build refuses an interpreter the feature did not verify"
_REMOTE_DOCKER_README = ".devcontainer/remote-docker/README.md"


@pytest.mark.parametrize(
    "phrase",
    [
        pytest.param(
            "the next build after it is `make build-no-cache PROFILE=<name>`",
            id="what to run after a clean",
        ),
        pytest.param(
            "the order between the two streams is not kept",
            id="the order of the two streams",
        ),
        pytest.param(
            "the plain log it writes in CI and not the terminal progress view",
            id="the view of the CLI",
        ),
        pytest.param(
            "A process the CLI leaves running with its output still open delays the "
            "end of the build until it exits",
            id="a process the CLI leaves running",
        ),
        pytest.param(
            "`Dev Containers: Rebuild Container` in an editor builds the same Python "
            "feature from the repository's `devcontainer.json` and not from a "
            "profile's override configuration, so its bundles can differ",
            id="what the rebuild of an editor builds",
        ),
        pytest.param(
            "and it runs without this check",
            id="the rebuild of an editor is not checked",
        ),
        pytest.param(
            "the layer that installed the interpreter is normally cached by the time "
            "a later step fails",
            id="when the layer is cached",
        ),
        pytest.param(
            "For a profile that sets no `tool_ref`, building again changes nothing "
            f"for a release of {FIRST_UNVERIFIABLE} or later. The `version` of the "
            "Python feature in this checkout's `.devcontainer/devcontainer.json` has "
            f"to name a line below {FIRST_UNVERIFIABLE}, which the feature verifies "
            "with GPG and ends the build when that fails",
            id="what to set for a profile that pins nothing",
        ),
        pytest.param(
            "A profile that sets a `tool_ref` is built from the `.devcontainer` of "
            "that release and not from this checkout's, so a change to this "
            "checkout does not reach it",
            id="what a tool_ref is built from",
        ),
        pytest.param(
            "`tests/data/python-feature-by-release.json` lists the `version` of the "
            "Python feature in each release, and a test holds the first release that "
            "carries the pin to it",
            id="where the first release that carries the pin is read from",
        ),
        pytest.param(
            "A build of such a line or release that still prints the warning means "
            "python.org or the feature changed",
            id="what a warning on a lower line means",
        ),
        pytest.param(
            "Once the `version` names a line the feature verifies, or the `tool_ref` "
            "names a release that carries the pin, "
            "`make rebuild-no-cache PROFILE=<name>` removes the container",
            id="when to build again without the cache",
        ),
        pytest.param(
            "The note also says why building again cannot verify such an interpreter "
            "and what to set instead",
            id="what the failure note says",
        ),
    ],
)
def test_the_section_on_the_interpreter_says(phrase: str) -> None:
    assert phrase in collapse(_section(_DOCUMENT, _SECTION))


def test_the_section_names_the_release_a_tool_ref_is_pointed_at() -> None:
    first = lib_constant(FIRST_RELEASE_NAME)

    assert (
        f"Point `tool_ref` at `{first}` or a later release, the first whose Python "
        f"feature names a line below {FIRST_UNVERIFIABLE}"
    ) in collapse(_section(_DOCUMENT, _SECTION))


# The two pages that tell a person what to write as a `tool_ref` point to the section
# above for the refusal, and name as their example, and as what to pin, a release that
# carries the pin and not the floor, which a build refuses.
_PROFILES_PAGE = "docs/profiles.md"
_TOOL_REF_HEADING = "### `tool_ref`"
_SETUP_PAGE = "docs/environment-setup.md"
_UPGRADE_HEADING = "## Upgrading from a release before 3.0.0"
_THE_REFUSAL = f"[the refusal](devcontainer.md#{_anchor_of(_SECTION)})"


def test_the_profiles_page_gives_a_release_that_builds_as_the_tool_ref_example() -> (
    None
):
    first = lib_constant(FIRST_RELEASE_NAME)
    section = collapse(_section(_PROFILES_PAGE, _TOOL_REF_HEADING))

    assert f"such as `{first}`" in section
    assert f'"tool_ref": "{first}"' in section
    assert f'"tool_ref": "{tool_ref.FLOOR}"' not in section, (
        "the floor is a release a build refuses, so it is no example of what to write"
    )


def test_the_profiles_page_says_a_build_refuses_a_release_before_the_pin() -> None:
    first = lib_constant(FIRST_RELEASE_NAME)
    section = collapse(_section(_PROFILES_PAGE, _TOOL_REF_HEADING))

    assert (
        f"A release between that floor and `{first}` passes the schema, and a build "
        f"of one is refused, because the Python feature of its image is not verified "
        f"({_THE_REFUSAL})."
    ) in section


def test_the_upgrade_note_says_a_build_refuses_a_release_before_the_pin() -> None:
    first = lib_constant(FIRST_RELEASE_NAME)
    section = collapse(_section(_SETUP_PAGE, _UPGRADE_HEADING))

    assert (
        f"A build also refuses a release before `{first}`, so pin that one or a later "
        f"release ({_THE_REFUSAL})."
    ) in section


def test_the_upgrade_note_ends_a_container_by_pinning_a_release_that_builds() -> None:
    first = lib_constant(FIRST_RELEASE_NAME)
    section = collapse(_section(_SETUP_PAGE, _UPGRADE_HEADING))

    assert f"To end it, pin `{first}` or a later release in the profile" in section
    assert f"To end it, pin `{tool_ref.FLOOR}`" not in section


# What the section said before, and each part of which is false of the image now: that
# the log says why cosign was not used, that a build without the cache fetches cosign
# again, and that the files of a release can be waited for.
_STALE_IN_THE_SECTION = [
    "says why cosign was not used",
    "fetches cosign again",
    "not published or not reachable",
    "until they are",
    "newer than its signature",
]


@pytest.mark.parametrize("phrase", _STALE_IN_THE_SECTION)
def test_the_section_on_the_interpreter_does_not_say(phrase: str) -> None:
    assert phrase not in collapse(_section(_DOCUMENT, _SECTION))


def test_the_section_does_not_say_that_an_editor_builds_the_same_image() -> None:
    assert "the same image" not in collapse(_section(_DOCUMENT, _SECTION))


def test_the_step_that_runs_the_cli_points_to_the_refusal() -> None:
    # Step 6 since the gcp store-publish step left the list: the build seeds
    # the configuration on every kind and runs no publish step.
    step = _item_starting(_DOCUMENT, "6. `devcontainer up --override-config")

    assert f"(#{_anchor_of(_SECTION)})" in step
    assert "propagates its exit code" not in step, (
        "the exit code of the CLI is not always the one the build ends with"
    )


def test_the_checks_before_a_build_name_the_tools_of_the_relay() -> None:
    checks = _item_starting(
        _DOCUMENT, "1. The checks, which come before anything is made or removed"
    )
    tools = checks.split("The tools must be installed", 1)[1].split(" - ", 1)[0]

    assert [name for name in RELAY_PACKAGES if f"`{name}`" not in tools] == []


def test_the_readme_of_the_scripts_says_when_the_relay_tools_are_checked() -> None:
    assert "before a rebuild removes anything" in collapse(_text(_REMOTE_DOCKER_README))


def test_the_readme_of_the_scripts_says_a_build_must_be_given_its_tool_ref() -> None:
    assert (
        "`rd_devcontainer_up` refuses a build that was not given `TOOL_REF` before it "
        "starts the CLI"
    ) in collapse(_text(_REMOTE_DOCKER_README))


def test_the_readme_of_the_scripts_says_the_streams_are_not_kept_in_order() -> None:
    assert "the order between the two streams is not kept" in collapse(
        _text(_REMOTE_DOCKER_README)
    )
