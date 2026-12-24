"""The rule that refuses an unsafe URL of origin, once in Python and once in shell.

The resolver (`devcontainer_config.tool_ref.parse_origin`) and every command of
`container.sh` that reads origin (`rdc_refuse_origin`) apply one rule each, since a
language cannot call the other's function. Each is held to the table of
`tests/origin_password_cases.py` on its own, and one case says that the two give the
same answer to every row, which is what keeps them from drifting. A URL is refused for a
password, for white space or a control character, or for a port that is not a number. A
refusal names the problem and the fix and holds no part of the user-info: not the user
name, not the password, not a percent-encoded form, not a digest of either.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import _function_body
from docker_stub import command_timeout
from origin_password_cases import (
    CASES,
    FIX,
    INSTEAD_OF_LINE,
    MESSAGES,
    Case,
    Refusal,
    holds_no_part_of_the_user_info,
    made_for_the_run,
)
from tool_ref_support import tool_ref_module

_ROOT = Path(__file__).resolve().parents[1]
_CONTAINER_SH = _ROOT / ".devcontainer" / "remote-docker" / "container.sh"
_LIB_SH = _ROOT / ".devcontainer" / "remote-docker" / "lib.sh"

# The one entry of the rule in shell, and the functions it is made of: every function of
# `container.sh` that is about the URL of an address or refuses one. They are defined
# together, so a helper that the rule gains is in the run without this file naming it.
_RULE = "rdc_refuse_origin"
_RULE_FUNCTION = re.compile(r"^(rdc_(?:url|refuse)_\w+)\(\)\s*\{", re.MULTILINE)

# What the brief of the decision names: each of these has a row, so no row can be
# dropped quietly.
_NAMED_CLASSES = (
    "a password that holds an at sign",
    "a password that ends in a colon",
    "a percent-encoded colon in the user name",
    "an ipv6 host and a password",
    "an at sign in the path",
    "a user name and an empty password",
    "a user name alone",
    "an scp-like address",
    "a path that holds a scheme separator",
    "a second host in the query after an at sign",
    "a second host in the fragment after an at sign",
    "a leading space before a password",
    "a line feed that starts a second key",
    "a password that holds a slash",
    "a password that holds a question mark",
    "a password that holds a number sign",
)

_IDS = [case.name for case in CASES]


def _python_verdict(url: str) -> tuple[Refusal, str]:
    """What the resolver refuses `url` for, and the message of that refusal."""
    module = tool_ref_module()
    try:
        module.parse_origin(url)
    except module.ToolRefError as error:
        message = str(error)
        for refusal, whole in MESSAGES.items():
            if message == whole:
                return refusal, message
        raise AssertionError(
            f"the resolver refused with a message the table does not know: {message}"
        ) from error
    return Refusal.NONE, ""


def _shell_rule_script(tmp_path: Path) -> Path:
    """A script that defines the functions of the rule, taken from `container.sh`, and
    runs the rule over its first argument. It is a file, so nothing a case writes can
    stall on a pipe."""
    text = _CONTAINER_SH.read_text(encoding="utf-8")
    definitions = "".join(
        f"{name}() {{\n{_function_body(name, text)}\n}}\n"
        for name in dict.fromkeys(_RULE_FUNCTION.findall(text))
    )
    script = tmp_path / "rule.sh"
    script.write_text(
        f'set -euo pipefail\nsource "{_LIB_SH}"\n{definitions}{_RULE} "$1"\n',
        encoding="utf-8",
    )
    return script


def _shell_rule(tmp_path: Path, url: str) -> subprocess.CompletedProcess[str]:
    """`rdc_refuse_origin` of `container.sh` run alone over `url`.

    The child's standard input is none. Exit status 0 is "not refused" and 1 is a
    refusal.
    """
    return subprocess.run(
        [shutil.which("bash") or "bash", str(_shell_rule_script(tmp_path)), url],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        check=False,
        timeout=command_timeout(),
    )


def _shell_verdict(done: subprocess.CompletedProcess[str]) -> Refusal:
    """What the shell rule refused for, read from the problem its message names."""
    if done.returncode == 0:
        return Refusal.NONE
    assert done.returncode == 1, done.stderr
    named = [refusal for refusal in MESSAGES if refusal.value in done.stderr]
    assert len(named) == 1, f"the refusal names {len(named)} problems: {done.stderr}"
    return named[0]


def test_the_table_has_a_row_for_every_class_the_decision_names() -> None:
    names = {case.name for case in CASES}

    assert set(_NAMED_CLASSES) <= names, (
        f"rows are missing: {set(_NAMED_CLASSES) - names}"
    )
    assert {case.refusal for case in CASES} == set(Refusal), (
        "a kind of refusal has no row"
    )


def test_every_row_has_its_own_name() -> None:
    assert len(set(_IDS)) == len(_IDS)


@pytest.mark.parametrize("case", CASES, ids=_IDS)
def test_the_resolver_refuses_what_the_table_says_and_nothing_else(case: Case) -> None:
    user, secret = made_for_the_run()

    refusal, message = _python_verdict(case.url(user, secret))

    assert refusal is case.refusal
    if refusal is not Refusal.NONE:
        assert message == MESSAGES[refusal]
        assert FIX in message
        assert (INSTEAD_OF_LINE in message) is (refusal is Refusal.PASSWORD)
        holds_no_part_of_the_user_info(message, user, secret)


@pytest.mark.parametrize("case", CASES, ids=_IDS)
def test_the_shell_rule_refuses_what_the_table_says_and_nothing_else(
    case: Case, tmp_path: Path
) -> None:
    user, secret = made_for_the_run()

    done = _shell_rule(tmp_path, case.url(user, secret))

    assert _shell_verdict(done) is case.refusal, done.stderr
    assert done.stdout == ""
    if case.refusal is Refusal.NONE:
        assert done.stderr == ""
    else:
        assert FIX in done.stderr
        assert (INSTEAD_OF_LINE in done.stderr) is (case.refusal is Refusal.PASSWORD)
        holds_no_part_of_the_user_info(done.stdout + done.stderr, user, secret)


def test_the_two_rules_agree_on_every_row_of_the_table(tmp_path: Path) -> None:
    """Both languages answer each row alike, and both name the problem and the fix
    alike."""
    user, secret = made_for_the_run()
    disagreements: list[str] = []
    for case in CASES:
        url = case.url(user, secret)
        python_refusal, message = _python_verdict(url)
        done = _shell_rule(tmp_path, url)
        shell_refusal = _shell_verdict(done)
        if python_refusal is not shell_refusal:
            disagreements.append(
                f"{case.name}: python {python_refusal}, shell {shell_refusal}"
            )
        if python_refusal is not Refusal.NONE and python_refusal is shell_refusal:
            assert (
                python_refusal.value in message and python_refusal.value in done.stderr
            ), case.name
            assert FIX in message and FIX in done.stderr, case.name
            assert (INSTEAD_OF_LINE in message) == (INSTEAD_OF_LINE in done.stderr), (
                case.name
            )

    assert disagreements == []
