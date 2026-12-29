"""The rule that refuses an unsafe URL of origin, once in Python and once in shell.

The resolver (`devcontainer_config.tool_ref.parse_origin`) and every command of
`container.sh` that reads origin (`rdc_refuse_origin`) apply one rule each, since a
language cannot call the other's function. Each is held to the table of
`tests/origin_password_cases.py` on its own, and one case says that the two give the
same answer to every row, which is what keeps them from drifting. A URL is refused for a
password, for a character that is not printable ASCII (white space and control
characters included), or for a port that is not a number. A refusal names the problem
and the fix and holds no part of the user-info: not the user name, not the password, not
a percent-encoded form, not a digest of either.

The shell copy runs under each distinct bash the machine has (`/bin/bash`, which is 3.2
on macOS, and the first bash on PATH), and the cases about characters run under the C
locale, a UTF-8 locale and no locale setting, since a rule that depends on the locale
answers differently from one machine to the next.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from origin_password_cases import (
    CASES,
    FIX,
    INSTEAD_OF_LINE,
    MESSAGES,
    UNUSABLE,
    Case,
    Refusal,
    holds_no_part_of_the_user_info,
    made_for_the_run,
)
from origin_shell_support import (
    LOCALES,
    RULE,
    SHELLS,
    run_call,
    run_function,
    text,
)
from tool_ref_support import tool_ref_module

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
    "a leading dash",
    "an option that runs a command",
    "an scp-like address with a colon in the user",
    "an scp-like address with an at sign in its path and no user name",
    "an scp-like address with an at sign in its path",
    "a relative path with a colon and an at sign after a slash",
    "a line feed that starts a second key",
    "a password that holds a slash",
    "a password that holds a question mark",
    "a password that holds a number sign",
    "a no-break space in the path",
    "a zero-width space in the path",
    "a letter with an accent in the path",
)

_IDS = [case.name for case in CASES]

# The first printable ASCII character and the last: every character of a URL is one of
# these 0x21 to 0x7E, and nothing outside them is.
_FIRST_PRINTABLE = 0x21
_LAST_PRINTABLE = 0x7E

# The rows whose refusal is a character that is not ASCII at all, which is the part of
# the rule that a locale could change the answer to.
_NON_ASCII_ROWS = [
    case
    for case in CASES
    if case.refusal is UNUSABLE and any(ord(c) > 0x7F for c in case.template)
]

_ON_EACH_SHELL = pytest.mark.parametrize("shell", SHELLS.values(), ids=SHELLS)
_IN_EACH_LOCALE = pytest.mark.parametrize("locale", LOCALES.values(), ids=LOCALES)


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


def _shell_rule(
    tmp_path: Path, url: str, shell: str, locale: str | None = None
) -> subprocess.CompletedProcess[bytes]:
    """`rdc_refuse_origin` of `container.sh` run alone over `url`.

    The child's standard input is none. Exit status 0 is "not refused" and 1 is a
    refusal.
    """
    return run_function(tmp_path, RULE, url, login_shell=shell, locale=locale)


def _shell_verdict(done: subprocess.CompletedProcess[bytes]) -> Refusal:
    """What the shell rule refused for, read from the problem its message names."""
    _, stderr = text(done)
    if done.returncode == 0:
        return Refusal.NONE
    assert done.returncode == 1, stderr
    named = [refusal for refusal in MESSAGES if refusal.value in stderr]
    assert len(named) == 1, f"the refusal names {len(named)} problems: {stderr}"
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


def test_the_shells_a_case_runs_under_include_the_system_bash() -> None:
    """On a machine that has `/bin/bash` it is one of them, so a case about the shell
    copy is never run under a newer bash alone."""
    assert any(path == "/bin/bash" for path in SHELLS.values()), SHELLS


@pytest.mark.parametrize("case", CASES, ids=_IDS)
def test_the_resolver_refuses_what_the_table_says_and_nothing_else(case: Case) -> None:
    user, secret = made_for_the_run()

    refusal, message = _python_verdict(case.url(user, secret))

    assert refusal is case.refusal
    if refusal is not Refusal.NONE:
        assert message == MESSAGES[refusal]
        assert FIX in message
        assert (INSTEAD_OF_LINE in message) is (refusal is Refusal.CREDENTIAL)
        holds_no_part_of_the_user_info(message, user, secret)


@_ON_EACH_SHELL
@pytest.mark.parametrize("case", CASES, ids=_IDS)
def test_the_shell_rule_refuses_what_the_table_says_and_nothing_else(
    case: Case, shell: str, tmp_path: Path
) -> None:
    user, secret = made_for_the_run()

    done = _shell_rule(tmp_path, case.url(user, secret), shell)

    stdout, stderr = text(done)
    assert _shell_verdict(done) is case.refusal, stderr
    assert stdout == ""
    if case.refusal is Refusal.NONE:
        assert stderr == ""
    else:
        assert FIX in stderr
        assert (INSTEAD_OF_LINE in stderr) is (case.refusal is Refusal.CREDENTIAL)
        holds_no_part_of_the_user_info(stdout + stderr, user, secret)


@_ON_EACH_SHELL
def test_the_two_rules_agree_on_every_row_of_the_table(
    shell: str, tmp_path: Path
) -> None:
    """Both languages answer each row alike, and both name the problem and the fix
    alike."""
    user, secret = made_for_the_run()
    disagreements: list[str] = []
    for case in CASES:
        url = case.url(user, secret)
        python_refusal, message = _python_verdict(url)
        done = _shell_rule(tmp_path, url, shell)
        _, stderr = text(done)
        shell_refusal = _shell_verdict(done)
        if python_refusal is not shell_refusal:
            disagreements.append(
                f"{case.name}: python {python_refusal}, shell {shell_refusal}"
            )
        if python_refusal is not Refusal.NONE and python_refusal is shell_refusal:
            assert python_refusal.value in message and python_refusal.value in stderr, (
                case.name
            )
            assert FIX in message and FIX in stderr, case.name
            assert (INSTEAD_OF_LINE in message) == (INSTEAD_OF_LINE in stderr), (
                case.name
            )

    assert disagreements == []


# ---------------------------------------------------------------------------
# printable ASCII, whatever the locale says
# ---------------------------------------------------------------------------


@_ON_EACH_SHELL
@_IN_EACH_LOCALE
@pytest.mark.parametrize(
    "case", _NON_ASCII_ROWS, ids=[case.name for case in _NON_ASCII_ROWS]
)
def test_the_shell_refuses_a_character_outside_ascii_in_every_locale(
    case: Case, locale: str | None, shell: str, tmp_path: Path
) -> None:
    """The answer to a character that is not ASCII is the same under the C locale, under
    a UTF-8 locale and under none, since the shell cannot read white space or a
    printable character the same way in all of them."""
    user, secret = made_for_the_run()

    done = _shell_rule(tmp_path, case.url(user, secret), shell, locale)

    _, stderr = text(done)
    assert _shell_verdict(done) is Refusal.UNUSABLE, stderr
    assert "setlocale" not in stderr, stderr


_BYTE_LOOP = """\
for code in $(seq 1 255); do
  printf -v char '%b' "\\\\0$(printf '%03o' "$code")"
  url="https://github.com/owner/repo${char}.git"
  status=0
  ( rdc_refuse_origin "$url" ) > /dev/null 2>&1 || status=$?
  printf '%s %s\\n' "$code" "$status"
done
"""


@_ON_EACH_SHELL
@_IN_EACH_LOCALE
def test_the_shell_accepts_a_byte_of_a_path_when_it_is_printable_ascii_and_no_other(
    locale: str | None, shell: str, tmp_path: Path
) -> None:
    """Every byte from 0x01 to 0xFF is put in the path of a URL on its own: a byte is
    accepted from 0x21 to 0x7E, and refused outside them, which is a space, a control
    character, the delete character and every byte of a character outside ASCII, valid
    UTF-8 or not."""
    done = run_call(tmp_path, _BYTE_LOOP, login_shell=shell, locale=locale)

    stdout, stderr = text(done)
    assert done.returncode == 0, stderr
    answers = {
        int(code): int(status)
        for code, status in (line.split() for line in stdout.splitlines())
    }
    assert sorted(answers) == list(range(1, 256)), "every byte was tried"
    wrong = sorted(
        code
        for code, status in answers.items()
        if (status == 0) is not (_FIRST_PRINTABLE <= code <= _LAST_PRINTABLE)
    )
    assert wrong == [], (
        f"bytes accepted or refused against the rule (0x21 to 0x7e is accepted): "
        f"{[hex(code) for code in wrong]}"
    )


def test_the_resolver_accepts_printable_ascii_in_a_path_and_nothing_else() -> None:
    """Every character of the first 12288 code points is put in the path of a URL on its
    own, and the answer is the one the shell copy gives for a byte: accepted from 0x21
    to 0x7E, refused outside them. The code points that Unicode calls printable are
    among the refused."""
    module = tool_ref_module()
    wrong: list[str] = []
    for code in range(1, 0x3000):
        url = f"https://github.com/owner/repo{chr(code)}.git"
        try:
            module.parse_origin(url)
            accepted = True
        except module.ToolRefError:
            accepted = False
        if accepted is not (_FIRST_PRINTABLE <= code <= _LAST_PRINTABLE):
            wrong.append(hex(code))

    assert wrong == [], (
        f"code points accepted or refused against the rule: {wrong[:20]}"
    )
