"""Every test has a time limit, read from one environment variable.

A test that stops making progress holds the whole run, and nothing says which test it
was. `pytest-timeout` ends a test that runs past `PYTEST_TIMEOUT` seconds: it fails that
test by name, prints where the test was waiting, and runs the tests after it. The
Makefile exports one default for the variable, `make test` and `make coverage` take it
from there, and a person or a runner sets its own on the command line or in the
environment.

The cases pin these things. The dev group installs the plugin and `pyproject.toml` makes
pytest refuse to run without it. The Makefile has one default, and no recipe that runs
pytest names a limit of its own, which would win over the variable. The recipes hand
pytest the default or the caller's value. `make help` says what the variable is and
what its default is, and the setup guide names it. A real pytest run, in a child
process over a scratch test that waits forever, in the test or in a fixture it uses,
ends that test at the limit and reports it by name: serially, with `-n 2` and under
`--cov`. The same run stops with a usage error that names the variable when it is
given a limit that is not a positive number of seconds, and goes on to run its tests
with a good limit or none. And a wait for such a run that is cut short leaves no child
of it running.
"""

from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import tomllib
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from conftest import _makefile_text
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from executable_support import child_timeout_seconds
from test_makefile_contract import _help_recipe_body, _pytest_recipe_body, _run_make
from workflow_steps import write_stub

_ROOT = find_root(Path(__file__).resolve().parent)

# The variable pytest-timeout reads and the Makefile exports, and the plugin's name.
_LIMIT_ENV_VAR = "PYTEST_TIMEOUT"
_PLUGIN = "pytest-timeout"

# The limit a scratch run gets, small so that the case ends quickly. The case waits for
# a scratch run for `_WAIT_ENV_VAR` seconds, which is the bound that fails it when the
# limit does not end the test that waits. `_MAKE_ENV_VAR` bounds `make`. Each is read
# through the shared reader, as every timeout of this suite is.
_CHILD_LIMIT_ENV_VAR = "TIME_LIMIT_TEST_CHILD_LIMIT_SECONDS"
_DEFAULT_CHILD_LIMIT_SECONDS = 1.0
_WAIT_ENV_VAR = "TIME_LIMIT_TEST_TIMEOUT_SECONDS"
_DEFAULT_WAIT_SECONDS = 120.0
_MAKE_ENV_VAR = "TIME_LIMIT_TEST_MAKE_TIMEOUT_SECONDS"


def _pyproject() -> dict[str, Any]:
    return tomllib.loads((_ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def _makefile_default() -> str:
    match = re.search(
        rf"^export {_LIMIT_ENV_VAR} \?= (\S+)\s*$", _makefile_text(), re.MULTILINE
    )
    assert match is not None, f"the Makefile has no `export {_LIMIT_ENV_VAR} ?=` line"
    return match.group(1)


# ---------------------------------------------------------------------------
# The configuration
# ---------------------------------------------------------------------------


def test_the_dev_group_installs_the_plugin() -> None:
    dev = _pyproject()["dependency-groups"]["dev"]
    assert any(re.match(rf"{_PLUGIN}\b", str(entry)) for entry in dev), (
        f"the dev group lacks {_PLUGIN}: {dev}"
    )


def test_pytest_refuses_to_run_without_the_plugin_and_pins_its_method() -> None:
    options = _pyproject()["tool"]["pytest"]["ini_options"]
    assert _PLUGIN in str(options.get("required_plugins", "")).split(), (
        "pytest would run with no limit if the plugin were missing: name it in "
        f"`required_plugins`: {options}"
    )
    assert options.get("timeout_method") == "signal", (
        "the `thread` method ends the whole run with os._exit, so no test after the "
        f"slow one runs and a serial run names nothing: {options}"
    )


def test_the_makefile_has_one_default_that_is_a_positive_number() -> None:
    default = float(_makefile_default())
    assert default > 0, f"the default limit is {default}"


@pytest.mark.parametrize("target", ["test", "coverage"])
def test_no_recipe_names_a_limit_of_its_own(target: str) -> None:
    recipe = _pytest_recipe_body(_makefile_text(), target)
    assert _LIMIT_ENV_VAR not in recipe, (
        f"the {target} recipe sets {_LIMIT_ENV_VAR} itself: {recipe!r}"
    )
    assert "--timeout" not in recipe, (
        f"the {target} recipe hands pytest a limit that wins over {_LIMIT_ENV_VAR}: "
        f"{recipe!r}"
    )


def test_make_help_names_the_variable_and_says_its_default() -> None:
    row = re.search(
        rf'row "{_LIMIT_ENV_VAR}=<secs>"\s+""\s+"([^"]*)"',
        _help_recipe_body(_makefile_text()),
    )
    assert row is not None, f"make help has no OPTIONS row for {_LIMIT_ENV_VAR}"
    assert f"Default {_makefile_default()}" in row.group(1), (
        "the row does not say the default"
    )


def test_the_setup_guide_names_the_variable() -> None:
    guide = (_ROOT / "docs" / "environment-setup.md").read_text(encoding="utf-8")
    assert _LIMIT_ENV_VAR in guide, (
        f"docs/environment-setup.md does not say what {_LIMIT_ENV_VAR} is"
    )


# ---------------------------------------------------------------------------
# What a recipe hands pytest
# ---------------------------------------------------------------------------

# Appends the limit it was started with to the file named by STUB_LOG.
_UV_STUB = 'echo "${PYTEST_TIMEOUT-unset}" >> "$STUB_LOG"'


@pytest.mark.parametrize("target", ["test", "coverage"])
@pytest.mark.parametrize("callers_own", [False, True], ids=["default", "callers"])
def test_a_recipe_hands_pytest_the_default_or_the_callers_limit(
    tmp_path: Path, target: str, callers_own: bool
) -> None:
    default = _makefile_default()
    # A value that is not the default, so the case can tell which one pytest was given.
    callers = f"{float(default) + 1:g}"
    log = tmp_path / "limits.log"
    log.write_text("", encoding="utf-8")
    stub = write_stub(tmp_path / "stubs", "uv", _UV_STUB)
    env = {
        name: value
        for name, value in os.environ.items()
        if name not in (_LIMIT_ENV_VAR, "MAKEFLAGS", "MFLAGS", "MAKELEVEL")
    }
    if callers_own:
        env[_LIMIT_ENV_VAR] = callers
    env["PATH"] = f"{stub.parent}{os.pathsep}{env['PATH']}"
    env["STUB_LOG"] = str(log)

    done = _run_make(target, env=env, timeout_env_var=_MAKE_ENV_VAR)

    expected = callers if callers_own else default
    assert log.read_text(encoding="utf-8").split() == [expected], (
        f"`make {target}` did not run pytest with {_LIMIT_ENV_VAR}={expected}:\n"
        f"{done.stdout}{done.stderr}"
    )


# ---------------------------------------------------------------------------
# A real run
# ---------------------------------------------------------------------------

_SCRATCH_FILE = "test_scratch.py"
_WAITING_TEST = "test_waits_for_something_that_never_happens"
_WAITING_FUNCTION = "wait_for_something_that_never_happens"
_FINISHING_TEST = "test_finishes_at_once"

# Two ways a session runs its tests: in one process, and in two worker processes.
_SERIAL = pytest.param(["-n", "0"], id="serial")
_XDIST = pytest.param(["-n", "2"], id="xdist")

_SCRATCH_SOURCE = f"""\
import threading


def {_WAITING_FUNCTION}():
    threading.Event().wait()


def {_WAITING_TEST}():
    {_WAITING_FUNCTION}()


def {_FINISHING_TEST}():
    assert True
"""

# The same wait, in a fixture that the waiting test uses: it is in the setup of that
# test and not in the test.
_FIXTURE_NAME = "something_that_is_never_ready"
_FIXTURE_SOURCE = f"""\
import threading

import pytest


def {_WAITING_FUNCTION}():
    threading.Event().wait()


@pytest.fixture
def {_FIXTURE_NAME}():
    {_WAITING_FUNCTION}()


def {_WAITING_TEST}({_FIXTURE_NAME}):
    assert True


def {_FINISHING_TEST}():
    assert True
"""


def _kill_group(child: subprocess.Popen[str]) -> None:
    """SIGKILL to the child and every process it started, which are its process group
    because it leads a session of its own."""
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except ProcessLookupError:
        # Nothing of the group is left: the child and its workers have all ended.
        pass


@contextmanager
def _in_a_group_of_its_own(
    argv: Sequence[str], *, env: Mapping[str, str], cwd: Path
) -> Iterator[subprocess.Popen[str]]:
    """`argv` as a child in a session of its own, with its output piped back, and its
    whole group killed however the block ends.

    The block ends by an exception as well as by the child's output: the run that holds
    a case has a limit of its own, and when that is the lower one the plugin fails the
    case while it waits here. Leaving the block then waits for the child, which is
    still running, and so the case would never end and the child would be left behind.
    """
    with subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    ) as child:
        try:
            yield child
        finally:
            _kill_group(child)
            # The group is dead, so the wait returns at once; the bound keeps a case
            # that ends oddly from ever waiting without one.
            child.wait(timeout=child_timeout_seconds())


# The suite's own conftest, which a child loads as a plugin of this name: the scratch
# folder has none, and this one is what refuses a limit that is not a number of seconds.
_SUITE_CONFTEST = "conftest"


def _import_path() -> str:
    """The directories a child imports the suite's conftest and what it imports from:
    the suite's own folder, and the `pythonpath` of the pytest configuration, which a
    child applies only after it has loaded the plugins it was told to."""
    configured = _pyproject()["tool"]["pytest"]["ini_options"]["pythonpath"]
    return os.pathsep.join(
        [
            str(Path(__file__).resolve().parent),
            *(str(_ROOT / entry) for entry in configured),
        ]
    )


def _run_pytest(
    scratch: Path, source: str, arguments: Sequence[str], limit: str | None
) -> tuple[int, str]:
    """`pytest` over a scratch test with the source `source`, with `limit` in the limit
    variable or the variable unset when `limit` is `None`, in a child process of its
    own: its status and everything it printed.

    The child runs under this repository's pytest configuration and with this suite's
    conftest, and with none of the variables of the run around it that would change
    what it does. It runs in a session of its own, so that when it fails to end at the
    limit its whole group, workers included, is killed and the case fails, instead of
    leaving processes behind. It keeps its base temporary directory under the scratch
    folder. By default a session with workers uses the shared root of this user's
    pytest runs, and pytest removes the old runs there when the session ends, which
    takes as long as those runs are large and is no part of what the case checks.
    """
    wait = read_positive_seconds(_WAIT_ENV_VAR, _DEFAULT_WAIT_SECONDS)
    (scratch / _SCRATCH_FILE).write_text(source, encoding="utf-8")
    env = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith(("PYTEST_", "COV_CORE_", "COVERAGE_"))
    }
    if limit is not None:
        env[_LIMIT_ENV_VAR] = limit
    env["COVERAGE_FILE"] = str(scratch / ".coverage")
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [_import_path(), env.get("PYTHONPATH")])
    )
    argv = [
        sys.executable,
        "-m",
        "pytest",
        "-p",
        _SUITE_CONFTEST,
        "-p",
        "no:cacheprovider",
        "-c",
        str(_ROOT / "pyproject.toml"),
        f"--rootdir={scratch}",
        f"--basetemp={scratch / 'basetemp'}",
        "--tb=short",
        *arguments,
        str(scratch / _SCRATCH_FILE),
    ]
    with _in_a_group_of_its_own(argv, env=env, cwd=scratch) as child:
        try:
            printed, _ = child.communicate(timeout=wait)
        except subprocess.TimeoutExpired:
            _kill_group(child)
            printed, _ = child.communicate(timeout=wait)
            pytest.fail(
                f"pytest was still running {wait:g}s after it was started with "
                f"{_LIMIT_ENV_VAR}={limit!r}: the limit did not end the test that "
                f"waits.\n{printed}"
            )
    return child.returncode, printed


_EVERY_WAY_TO_RUN = [
    _SERIAL,
    _XDIST,
    pytest.param(["-n", "2", "--cov=.", "--cov-report="], id="coverage"),
]


def _run_a_wait_with_a_limit(
    scratch: Path, source: str, arguments: Sequence[str]
) -> tuple[str, str]:
    """`_run_pytest` over `source` with the limit of a scratch run, which must have
    ended with a failure: the limit it was given, as pytest prints it, and what it
    printed."""
    limit = read_positive_seconds(_CHILD_LIMIT_ENV_VAR, _DEFAULT_CHILD_LIMIT_SECONDS)
    status, printed = _run_pytest(scratch, source, arguments, str(limit))
    assert status == pytest.ExitCode.TESTS_FAILED, printed
    return f">{limit}s", printed


def _assert_ended_at_the_limit(
    printed: str, limit: str, *, named: Sequence[str], tally: str
) -> None:
    """`printed` names the test that waited as every string of `named`, gives the limit
    it ran past and the stack it waited in, and ends with `tally`, which counts the
    test that came after it as having run."""
    for name in named:
        assert name in printed, f"{name!r} is not in what pytest printed: {printed}"
    assert limit in printed, f"the limit is not in the report: {printed}"
    assert re.search(rf"\bin {_WAITING_FUNCTION}\b", printed), (
        f"no stack of the waiting thread: {printed}"
    )
    assert re.search(tally, printed), (
        f"the test after the slow one did not run: {printed}"
    )


@pytest.mark.parametrize("arguments", _EVERY_WAY_TO_RUN)
def test_a_test_that_waits_forever_fails_by_name_with_its_stack_and_the_rest_runs(
    tmp_path: Path, arguments: list[str]
) -> None:
    limit, printed = _run_a_wait_with_a_limit(tmp_path, _SCRATCH_SOURCE, arguments)

    _assert_ended_at_the_limit(
        printed,
        limit,
        named=[f"FAILED {_SCRATCH_FILE}::{_WAITING_TEST}"],
        tally=r"\b1 failed, 1 passed\b",
    )


@pytest.mark.parametrize("arguments", _EVERY_WAY_TO_RUN)
def test_a_fixture_that_waits_forever_errors_its_test_by_name_and_the_rest_runs(
    tmp_path: Path, arguments: list[str]
) -> None:
    limit, printed = _run_a_wait_with_a_limit(tmp_path, _FIXTURE_SOURCE, arguments)

    _assert_ended_at_the_limit(
        printed,
        limit,
        named=[
            f"ERROR at setup of {_WAITING_TEST}",
            f"ERROR {_SCRATCH_FILE}::{_WAITING_TEST}",
        ],
        tally=r"\b1 passed, 1 error\b",
    )


# ---------------------------------------------------------------------------
# A limit that is not a number of seconds
# ---------------------------------------------------------------------------

_PASSING_SOURCE = "def test_passes():\n    assert True\n"


@pytest.mark.parametrize(
    "value",
    [
        pytest.param("0", id="zero"),
        pytest.param("-5", id="negative"),
        pytest.param("nan", id="nan"),
        pytest.param("inf", id="infinite"),
        pytest.param("abc", id="word"),
        pytest.param("", id="empty"),
        pytest.param("300s", id="with-a-unit"),
    ],
)
def test_a_limit_that_is_not_a_positive_number_is_refused_by_name(
    tmp_path: Path, value: str
) -> None:
    status, printed = _run_pytest(tmp_path, _PASSING_SOURCE, ["-n", "0"], value)

    assert status == pytest.ExitCode.USAGE_ERROR, printed
    assert f"{_LIMIT_ENV_VAR}={value!r}" in printed, printed
    assert "positive number of seconds" in printed, printed
    assert "Traceback" not in printed, printed
    assert "INTERNALERROR" not in printed, printed
    assert not re.search(r"\b\d+ passed\b", printed), (
        f"a test ran under a limit that was refused: {printed}"
    )


def test_a_bad_limit_is_refused_before_a_worker_starts(tmp_path: Path) -> None:
    status, printed = _run_pytest(tmp_path, _PASSING_SOURCE, ["-n", "2"], "abc")

    assert status == pytest.ExitCode.USAGE_ERROR, printed
    assert f"{_LIMIT_ENV_VAR}='abc'" in printed, printed
    assert "Traceback" not in printed, printed
    assert not re.search(r"\b\d+ passed\b", printed), printed


@pytest.mark.parametrize("arguments", [_SERIAL, _XDIST])
@pytest.mark.parametrize(
    "limit", [pytest.param(None, id="unset"), pytest.param("300", id="seconds")]
)
def test_a_run_with_no_limit_or_a_positive_one_goes_on_to_run_its_tests(
    tmp_path: Path, arguments: list[str], limit: str | None
) -> None:
    status, printed = _run_pytest(tmp_path, _PASSING_SOURCE, arguments, limit)

    assert status == pytest.ExitCode.OK, printed
    assert re.search(r"\b1 passed\b", printed), printed


# ---------------------------------------------------------------------------
# A wait that does not run out
# ---------------------------------------------------------------------------

# A child that waits for as many seconds as its first argument says and then ends with
# status 0, so a child that was not killed is told from one that was by its status.
_WAITS_FOR_ITS_ARGUMENT = (
    "import sys, threading\nthreading.Event().wait(float(sys.argv[1]))\n"
)


class _Interrupted(Exception):
    """What ends a wait before it runs out: the failure the plugin raises in the run
    that holds this case, when that run has a lower limit than the child it waits
    for."""


def test_a_wait_that_is_interrupted_leaves_no_child_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wait = read_positive_seconds(_WAIT_ENV_VAR, _DEFAULT_WAIT_SECONDS)
    argv = [sys.executable, "-c", _WAITS_FOR_ITS_ARGUMENT, str(wait)]
    # The group is signaled for real, and the signal is recorded: a child's own
    # workers are in its group, and the child's status says nothing about them.
    signaled: list[tuple[int, int]] = []
    killpg = os.killpg

    def record_and_signal(pgid: int, sig: int) -> None:
        signaled.append((pgid, sig))
        killpg(pgid, sig)

    monkeypatch.setattr(os, "killpg", record_and_signal)

    with (
        pytest.raises(_Interrupted),
        _in_a_group_of_its_own(argv, env=os.environ, cwd=tmp_path) as child,
    ):
        raise _Interrupted

    assert child.returncode == -signal.SIGKILL, (
        "the child was not killed when the wait for it was interrupted: it went on "
        f"until its own bound of {wait:g}s and ended with status {child.returncode}"
    )
    assert signaled == [(child.pid, signal.SIGKILL)], (
        f"the group of the child was not the one signaled: {signaled}"
    )
