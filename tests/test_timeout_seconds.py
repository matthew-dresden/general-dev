"""`conftest.timeout_seconds` reads a test timeout from the environment and fails fast on a bad one.

Every test module that runs a subprocess takes its timeout from a named environment variable with a
named default. The reader that does that lives in `tests/conftest.py` once, so a module declares its
variable and its default and nothing else, and a malformed value stops the test with a message that
names the variable instead of reaching `subprocess.run` as a nonsense timeout.
"""

from __future__ import annotations

import conftest
import pytest

_VARIABLE = "TIMEOUT_SECONDS_TEST_VARIABLE"
_DEFAULT = 17.5


def test_an_unset_variable_gives_the_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(_VARIABLE, raising=False)
    assert conftest.timeout_seconds(_VARIABLE, _DEFAULT) == _DEFAULT


@pytest.mark.parametrize(
    ("raw", "expected"), [("0.5", 0.5), ("45", 45.0), (" 7 ", 7.0), ("1e2", 100.0)]
)
def test_a_positive_number_replaces_the_default(
    monkeypatch: pytest.MonkeyPatch, raw: str, expected: float
) -> None:
    monkeypatch.setenv(_VARIABLE, raw)
    assert conftest.timeout_seconds(_VARIABLE, _DEFAULT) == expected


@pytest.mark.parametrize("raw", ["", "soon", "0", "-1", "-0.5", "nan", "inf", "-inf"])
def test_any_other_value_fails_naming_the_variable_and_the_value(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv(_VARIABLE, raw)
    with pytest.raises(pytest.fail.Exception, match=_VARIABLE) as failure:
        conftest.timeout_seconds(_VARIABLE, _DEFAULT)
    assert repr(raw) in str(failure.value)
