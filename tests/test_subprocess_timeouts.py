"""Every process a shell or Makefile test starts is started with a timeout read from
configuration.

A test that starts a process and waits for it with no bound can hang a whole run on one
stuck `make` or `docker` stand-in, and a bound written into the call is a number no
environment can change. The convention of this repository is a timeout read from an
environment variable through `read_positive_seconds`, and the shell and Makefile suites
take theirs from one place, `docker_stub.command_timeout`.

The cases read the source of the test modules of those suites and fail on a `subprocess`
call that has no `timeout`, or has one that is a number written into the call.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parent

# The modules of the suites that run `make`, `container.sh` and the scripts around them,
# and the support modules they share.
GUARDED_MODULES = (
    "build_support.py",
    "docker_stub.py",
    "test_allow_unsaved_targets.py",
    "test_build_failures.py",
    "test_container_lifecycle.py",
    "test_container_side_removals.py",
    "test_devcontainer_cli_install.py",
    "test_engine_container_path.py",
    "test_make_exec.py",
    "test_make_init_hint.py",
    "test_postcreate_hooks.py",
    "test_printed_commands.py",
    "test_profile_build.py",
    "test_profile_build_pinned.py",
    "test_profile_build_remote.py",
)

# What a timeout may be read through.
READERS = ("command_timeout", "read_positive_seconds")

_STARTERS = ("run", "check_output", "check_call", "call", "Popen")


def _subprocess_calls(source: str) -> list[ast.Call]:
    """Every call of a `subprocess` function that starts a process, in the source."""
    calls: list[ast.Call] = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "subprocess"
            and node.func.attr in _STARTERS
        ):
            calls.append(node)
    return calls


def _timeout_problem(call: ast.Call) -> str | None:
    """What is wrong with the timeout of `call`, or `None` when it is read from
    configuration."""
    given = [keyword for keyword in call.keywords if keyword.arg == "timeout"]
    if not given:
        return "has no timeout"
    value = given[0].value
    if (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id in READERS
    ):
        return None
    return "has a timeout that is not read through " + " or ".join(READERS)


def _problems(source: str) -> list[str]:
    return [
        f"line {call.lineno}: subprocess.{getattr(call.func, 'attr', '?')} {problem}"
        for call in _subprocess_calls(source)
        if (problem := _timeout_problem(call)) is not None
    ]


@pytest.mark.parametrize("name", GUARDED_MODULES)
def test_every_process_a_guarded_module_starts_has_a_configured_timeout(
    name: str,
) -> None:
    source = (_TESTS / name).read_text(encoding="utf-8")

    assert _problems(source) == []


def test_the_guard_finds_a_call_with_no_timeout_and_one_with_a_number() -> None:
    source = (
        "import subprocess\n"
        "subprocess.run(['true'])\n"
        "subprocess.run(['true'], timeout=60)\n"
        "subprocess.run(['true'], timeout=command_timeout())\n"
    )

    found = _problems(source)

    assert len(found) == 2
    assert "line 2" in found[0] and "no timeout" in found[0]
    assert "line 3" in found[1] and "not read" in found[1]


def test_the_guarded_modules_start_processes_for_the_guard_to_read() -> None:
    total = sum(
        len(_subprocess_calls((_TESTS / name).read_text(encoding="utf-8")))
        for name in GUARDED_MODULES
    )

    assert total > 0, (
        "the modules guarded here start no process, so the guard reads nothing"
    )
