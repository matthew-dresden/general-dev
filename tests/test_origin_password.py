"""The rule that refuses a password in the URL of origin, once in Python and once in shell.

The resolver (`devcontainer_config.tool_ref.parse_origin`) and every command of `container.sh` that
reads origin (`rdc_refuse_password_in_origin`) apply one rule each, since a language cannot call the
other's function. Each is held to the table of `tests/origin_password_cases.py` on its own, and one
case says that the two give the same answer to every row, which is what keeps them from drifting.
A refusal names the problem and the fix and holds no part of the user-info: not the user name,
not the password, not a percent-encoded form, not a digest of either.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import _function_body
from docker_stub import command_timeout
from origin_password_cases import (
    CASES,
    FIX,
    PASSWORD_REFUSAL,
    PROBLEM,
    Case,
    holds_no_part_of_the_user_info,
    made_for_the_run,
)
from tool_ref_support import tool_ref_module

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_LIB_SH = _ROOT / ".devcontainer" / "remote-docker" / "lib.sh"
_RULE = "rdc_refuse_password_in_origin"

# What the brief of the decision names: each of these has a row, so no row can be dropped quietly.
_NAMED_CLASSES = (
    "a password that holds an at sign",
    "a percent-encoded colon in the user name",
    "an ipv6 host and a password",
    "an at sign in the path",
    "a user name and an empty password",
    "a user name alone",
    "an scp-like address",
)

_IDS = [case.name for case in CASES]


def _python_verdict(url: str) -> tuple[bool, str]:
    """Whether the resolver refuses `url` for a password, and the message of that refusal."""
    module = tool_ref_module()
    try:
        module.parse_origin(url)
    except module.ToolRefError as error:
        return True, str(error)
    return False, ""


def _shell_rule(tmp_path: Path, url: str) -> subprocess.CompletedProcess[str]:
    """`rdc_refuse_password_in_origin` of `container.sh` run alone over `url`.

    The script is a file, and the child's standard input is none, so nothing a case writes can
    stall on a pipe. Exit status 0 is "not refused" and 1 is a refusal.
    """
    script = tmp_path / "rule.sh"
    body = _function_body(_RULE, _CONTAINER_SH.read_text(encoding="utf-8"))
    script.write_text(
        f'set -euo pipefail\nsource "{_LIB_SH}"\n{_RULE}() {{\n{body}\n}}\n{_RULE} "$1"\n',
        encoding="utf-8",
    )
    return subprocess.run(
        [shutil.which("bash") or "bash", str(script), url],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        check=False,
        timeout=command_timeout(),
    )


def test_the_table_has_a_row_for_every_class_the_decision_names() -> None:
    names = {case.name for case in CASES}

    assert set(_NAMED_CLASSES) <= names, f"rows are missing: {set(_NAMED_CLASSES) - names}"
    assert any(case.refused for case in CASES) and any(not case.refused for case in CASES)


@pytest.mark.parametrize("case", CASES, ids=_IDS)
def test_the_resolver_refuses_a_password_and_nothing_else(case: Case) -> None:
    user, secret = made_for_the_run()

    refused, message = _python_verdict(case.url(user, secret))

    assert refused is case.refused
    if case.refused:
        assert message == PASSWORD_REFUSAL
        holds_no_part_of_the_user_info(message, user, secret)


@pytest.mark.parametrize("case", CASES, ids=_IDS)
def test_the_shell_rule_refuses_a_password_and_nothing_else(case: Case, tmp_path: Path) -> None:
    user, secret = made_for_the_run()

    done = _shell_rule(tmp_path, case.url(user, secret))

    assert done.returncode == (1 if case.refused else 0), done.stderr
    assert done.stdout == ""
    if case.refused:
        assert PROBLEM in done.stderr and FIX in done.stderr
        holds_no_part_of_the_user_info(done.stdout + done.stderr, user, secret)
    else:
        assert done.stderr == ""


def test_the_two_rules_agree_on_every_row_of_the_table(tmp_path: Path) -> None:
    """Both languages answer each row alike, and both name the problem and the fix alike."""
    user, secret = made_for_the_run()
    disagreements: list[str] = []
    for case in CASES:
        url = case.url(user, secret)
        python_refuses, message = _python_verdict(url)
        done = _shell_rule(tmp_path, url)
        shell_refuses = done.returncode == 1
        if python_refuses != shell_refuses:
            disagreements.append(f"{case.name}: python {python_refuses}, shell {shell_refuses}")
        if python_refuses and shell_refuses:
            assert PROBLEM in message and PROBLEM in done.stderr, case.name
            assert FIX in message and FIX in done.stderr, case.name

    assert disagreements == []
