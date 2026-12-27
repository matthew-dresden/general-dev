"""The deadline of every case that reaches the runner through the stand-ins.

A case about a stand-in that never answers gives the runner the short deadline
(`deadline_seconds`), the one that ends that stand-in; a case that expects an answer
gives the runner the answer deadline (`answer_deadline_seconds`), which no load makes
a stand-in miss. This pin reads the three suites that put the stand-ins of
`tests/profile_ready_support.py` on PATH (`MacStubs.on_path`) as syntax and holds each
case to that rule, so the weakness behind general-dev#145 cannot return: a case that
reaches the runner with no deadline named, with a literal, or with the other kind's
deadline fails here before it runs.

The rule a case is held to is read from what it sets up: a case that makes a stand-in
never answer (`keychain_never_answers`) wants the short deadline, and a case that
reaches the runner without one wants the answer deadline. A helper that only forwards
its own `deadline` parameter to `on_path` is read through, so its callers are held to
the rule at their own call.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

_DIRECTORY = Path(__file__).resolve().parent

# The suites that put the stand-ins of `tests/profile_ready_support.py` on PATH.
_SUITES = (
    "test_creds_init_profile.py",
    "test_profile_push_engine.py",
    "test_profile_ready.py",
)

# The two readers of the deadlines a case can give the runner, in
# `tests/command_wait_support.py`, and what each is for.
_SHORT_READER = "deadline_seconds"
_ANSWER_READER = "answer_deadline_seconds"
_READERS = (_SHORT_READER, _ANSWER_READER)

# The setup that says a case wants the deadline that ends the stand-in it made.
_NEVER_ANSWERS = "keychain_never_answers"
_ON_PATH = "on_path"
_DEADLINE = "deadline"

# The variable a case that expects an answer reads its deadline from, which
# `tests/command_wait_support.py` must name once, where the other test deadline
# variables live.
_ANSWER_DEADLINE_VARIABLE = "COMMAND_WAIT_TEST_ANSWER_DEADLINE_SECONDS"

# The two cases this pin exists for (general-dev#145), named so their removal, or a
# move of either back to the short deadline, fails here by name.
_ANSWER_CASES = (
    "test_a_keychain_that_answers_in_bytes_that_are_not_text_stops_the_push",
    "test_a_keychain_that_answers_in_bytes_that_are_not_text_is_not_ready",
)


def _suites() -> list[tuple[str, ast.Module]]:
    """Each suite of `_SUITES` with its name, read and parsed."""
    return [
        (name, ast.parse((_DIRECTORY / name).read_text(encoding="utf-8")))
        for name in _SUITES
    ]


def _function_defs(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    """The functions a module defines at its top level, by name."""
    return {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}


def _calls(node: ast.AST) -> list[ast.Call]:
    """Every call in a node, however deeply it sits."""
    return [child for child in ast.walk(node) if isinstance(child, ast.Call)]


def _deadline_names(function: ast.FunctionDef) -> list[str]:
    """The deadlines a function's body names for the runner.

    Each call of the body that carries a `deadline` keyword contributes the reader its
    value names (`deadline_seconds` or `answer_deadline_seconds`), or the text the
    value spells when it names none of them, so the message of a failure says what the
    case named instead of the reader it had to name.
    """
    names: list[str] = []
    for call in _calls(function):
        for keyword in call.keywords:
            if keyword.arg != _DEADLINE:
                continue
            value = keyword.value
            if (
                isinstance(value, ast.Call)
                and isinstance(value.func, ast.Name)
                and value.func.id in _READERS
            ):
                names.append(value.func.id)
            else:
                names.append(ast.unparse(value))
    return names


def _cases_reaching_on_path(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    """Every function whose body reaches `on_path`, through calls of its own module.

    The reach is transitive over the module's own functions, so a case that hands the
    runner to a helper that calls `on_path` is held to the rule at its own call, where
    the deadline it wants is spelled.
    """
    functions = _function_defs(tree)
    reaching = {
        name
        for name, function in functions.items()
        if any(
            isinstance(call.func, ast.Attribute) and call.func.attr == _ON_PATH
            for call in _calls(function)
        )
    }
    grew = True
    while grew:
        grew = False
        for name, function in functions.items():
            if name in reaching:
                continue
            if any(
                isinstance(call.func, ast.Name) and call.func.id in reaching
                for call in _calls(function)
            ):
                reaching.add(name)
                grew = True
    return {name: functions[name] for name in sorted(reaching)}


def _forwards_its_parameter(function: ast.FunctionDef, names: list[str]) -> bool:
    """Whether `function` only passes its own `deadline` parameter on to `on_path`.

    Such a helper names no deadline of its own; the callers that give it one are held
    to the rule instead.
    """
    takes_the_parameter = any(arg.arg == _DEADLINE for arg in function.args.args)
    return takes_the_parameter and names == [_DEADLINE]


def test_every_case_that_reaches_the_runner_names_its_own_deadline() -> None:
    """No case reaches the runner with the other kind's deadline, or with none.

    A case that sets up a stand-in that never answers must name the short deadline,
    which is what ends that stand-in; a case that reaches the runner without one must
    name the answer deadline, which no load makes a stand-in miss. The rule is read
    from each case's own call, so a new case cannot inherit a deadline by leaving it
    out.
    """
    answered_by: list[str] = []
    ended_by: list[str] = []
    for name, tree in _suites():
        cases = _cases_reaching_on_path(tree)
        assert cases, f"no case of {name} reaches {_ON_PATH} any more; the pin is blind"
        for case, function in cases.items():
            names = _deadline_names(function)
            if _forwards_its_parameter(function, names):
                continue
            wants_short = any(
                isinstance(call.func, ast.Attribute)
                and call.func.attr == _NEVER_ANSWERS
                for call in _calls(function)
            )
            expected = _SHORT_READER if wants_short else _ANSWER_READER
            assert names == [expected], (
                f"{name}:{case} must give the runner {expected}() for its deadline "
                f"and names {names}"
            )
            (ended_by if wants_short else answered_by).append(case)
    assert answered_by, "no case expects an answer; the answer deadline has no reader"
    assert ended_by, (
        "no case wants the deadline that ends a stand-in that never answers"
    )
    for case in _ANSWER_CASES:
        assert case in answered_by, (
            f"{case} must be one of the cases that expect an answer, and the short "
            "deadline must never be the one it gives the runner"
        )


def test_the_answer_deadline_variable_is_documented_where_the_others_live() -> None:
    """The answer deadline's variable is named once, next to the other test deadlines.

    `tests/command_wait_support.py` is where the short deadline and the stand-in
    lifetime live, each named by its constant and described by the module docstring;
    the answer deadline is documented the same way, once, so a reader of one bound
    finds the others beside it and no second copy of the name can drift.
    """
    source = (_DIRECTORY / "command_wait_support.py").read_text(encoding="utf-8")
    assert source.count(_ANSWER_DEADLINE_VARIABLE) == 1, (
        f"{_ANSWER_DEADLINE_VARIABLE} must be named once in "
        "tests/command_wait_support.py, where the other test deadline variables live, "
        "so the suites and the documentation cannot drift apart"
    )
    docstring = ast.get_docstring(ast.parse(source))
    assert docstring is not None, (
        "tests/command_wait_support.py has no module docstring to document its bounds"
    )
    assert re.search(r"a case that expects an answer gives the runner", docstring), (
        "the module docstring must say what the deadline of a case that expects an "
        "answer is for, as it says what the other bounds are for"
    )
