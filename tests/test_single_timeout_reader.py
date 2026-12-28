"""A test timeout is read from the environment in one place:
`hostprobe.read_positive_seconds`.

That function is the repository's one reader of a positive-seconds variable. It names
the variable and the offending value when it rejects one, and it rejects zero,
negatives, `nan` and `inf`, none of which `float()` refuses and none of which is a
deadline. A test module that wraps its own `float(os.environ.get(...))` around a
timeout, or declares its own reader in `tests/conftest.py`, accepts all of them and
fails far from the cause. A named default constant and a call to the shared reader are
all a test module needs.

The scan reads every module under `tests/` as syntax, so it needs no import and no
subprocess. It flags `float(...)` over an environment read, and over a name assigned
from one in the same scope. A second set of cases feeds the detector sources of both
shapes, so the scan cannot pass by finding nothing.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import conftest
import pytest

_TESTS = Path(__file__).resolve().parent
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _is_environment_read(node: ast.AST) -> bool:
    """`os.environ.get(...)`, `os.environ[...]` or `os.getenv(...)`."""

    def is_os_attribute(value: ast.AST, attribute: str) -> bool:
        return (
            isinstance(value, ast.Attribute)
            and value.attr == attribute
            and isinstance(value.value, ast.Name)
            and value.value.id == "os"
        )

    if isinstance(node, ast.Subscript):
        return is_os_attribute(node.value, "environ")
    if isinstance(node, ast.Call):
        function = node.func
        if is_os_attribute(function, "getenv"):
            return True
        return (
            isinstance(function, ast.Attribute)
            and function.attr == "get"
            and is_os_attribute(function.value, "environ")
        )
    return False


def _in_scope(scope: ast.AST) -> Iterator[ast.AST]:
    """Every node of `scope`, without descending into a function nested inside it."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, _SCOPES):
            pending.extend(ast.iter_child_nodes(node))


def parsed_environment_lines(source: str) -> list[int]:
    """Line numbers where `source` turns an environment variable into a number with
    `float`."""
    tree = ast.parse(source)
    scopes = [tree, *(node for node in ast.walk(tree) if isinstance(node, _SCOPES))]
    lines: list[int] = []
    for scope in scopes:
        nodes = list(_in_scope(scope))
        from_environment = {
            target.id
            for node in nodes
            if isinstance(node, ast.Assign) and _is_environment_read(node.value)
            for target in node.targets
            if isinstance(target, ast.Name)
        }
        for node in nodes:
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "float"
                and len(node.args) == 1
            ):
                continue
            argument = node.args[0]
            reads_environment = any(
                _is_environment_read(inner) for inner in ast.walk(argument)
            )
            names_one = (
                isinstance(argument, ast.Name) and argument.id in from_environment
            )
            if reads_environment or names_one:
                lines.append(node.lineno)
    return sorted(lines)


@pytest.mark.parametrize(
    "source",
    [
        'float(os.environ.get("X", "30"))',
        'float(os.getenv("X", "30"))',
        'float(os.environ["X"])',
        'def f():\n    return float(os.environ.get("X", "30"))',
        'raw = os.environ.get("X")\nvalue = float(raw)',
        'def f():\n    raw = os.getenv("X")\n    return float(raw)',
        'x = {"timeout": float(os.environ.get("X", "30"))}',
        'from os import environ\nfloat(environ["X"])',
        'from os import environ as env\nfloat(env.get("X", "30"))',
        'from os import getenv\nfloat(getenv("X", "30"))',
        'import os as o\nfloat(o.environ["X"])',
        'import os as o\nfloat(o.getenv("X", "30"))',
        'environment = os.environ\nfloat(environment["X"])',
        'fetch = os.getenv\nfloat(fetch("X", "30"))',
        'def f():\n    e = os.environ\n    return float(e["X"])',
    ],
    ids=[
        "get",
        "getenv",
        "subscript",
        "in-function",
        "split",
        "split-in-function",
        "nested",
        "from-import-environ",
        "from-import-environ-renamed",
        "from-import-getenv",
        "import-os-as",
        "import-os-as-getenv",
        "one-hop-environ",
        "one-hop-getenv",
        "one-hop-in-function",
    ],
)
def test_the_scan_flags_a_float_over_an_environment_read(source: str) -> None:
    assert parsed_environment_lines(source) != []


@pytest.mark.parametrize(
    "source",
    [
        'read_positive_seconds("X", 30.0)',
        'float("1.5")',
        "float(len(items))",
        'def f(other):\n    raw = os.environ.get("X")\n    return float(other)',
        'def f():\n    raw = os.environ.get("X")\n    def g(raw):\n        return '
        "float(raw)",
        'name = os.environ.get("X")\ntimeout = read_positive_seconds(name, 30.0)',
        'def f():\n    e = os.environ\n    def g(e):\n        return float(e["X"])',
        'from os import getenv\nfloat(my_getenv("X", "30"))',
    ],
    ids=[
        "shared-reader",
        "literal",
        "unrelated-call",
        "other-name",
        "shadowed-name",
        "delegated",
        "shadowed-one-hop",
        "unbound-name",
    ],
)
def test_the_scan_leaves_a_call_to_the_shared_reader_alone(source: str) -> None:
    assert parsed_environment_lines(source) == []


def test_no_test_module_turns_an_environment_variable_into_a_timeout_itself() -> None:
    offenders = [
        f"{path.name}:{line}"
        for path in sorted(_TESTS.glob("*.py"))
        for line in parsed_environment_lines(path.read_text(encoding="utf-8"))
    ]
    assert offenders == [], (
        "read a timeout with "
        "`devcontainer_config.hostprobe.read_positive_seconds(env_var, default)` and a "
        f"named default constant, not `float(...)`: {offenders}"
    )


def test_conftest_declares_no_timeout_reader_of_its_own() -> None:
    assert not hasattr(conftest, "timeout_seconds")
