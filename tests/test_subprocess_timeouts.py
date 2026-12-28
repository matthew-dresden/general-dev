"""Every process the test suite starts is started with a timeout read from
configuration.

A test that starts a process and waits for it with no bound can hang a whole run on one
stuck `make`, `git` or stand-in, and a bound written into the call is a number no
environment can change. The convention of this repository is a timeout read from an
environment variable through `devcontainer_config.hostprobe.read_positive_seconds` with
a named default constant, and the suites that run `make`, `container.sh` and the scripts
around them take theirs from one place, `docker_stub.command_timeout`; the suites of the
launcher and its stand-ins take theirs from `executable_support.child_timeout_seconds`
and `command_wait_support`. This module is the one place that names the readers; a
module that reads its timeouts through one of them, or through a reader of its own that
returns one of them, complies.

The cases read every module under `tests/` as syntax, so no import and no subprocess is
needed, and fail on a start of a process that has no `timeout`, or one that is a number
written into the call. A start that waits for the child (`subprocess.run`,
`check_output`, `check_call`, `call`, and the launcher's `launch` and `launch_bytes`)
must carry a `timeout` the scan can trace to a reader: a call of one of the readers
above (bare, or qualified with its module, or through a name the module binds the
reader itself to, which is how a deferred import hands it over), a call of a
zero-argument reader the module defines for itself whose every `return` hands back such
a call, a name the module binds to such a call, or a parameter of the function the
start sits in, whose caller reads it from the environment. A start that does not wait
(`subprocess.Popen` and `launch_background`) cannot carry one: its module must bound the
child's wait somewhere, by holding the child with `executable_support.ended_at_exit`, by
ending the wait itself with `wait` or `communicate` under a reader's timeout, or by
building a child that ends itself after a lifetime read from configuration.

A call that forwards its keywords on (`**options`) hides what it was given, so it is
not compliant: a start names its timeout in the call, where the scan can read it.

The cases also feed the detector synthetic sources of every shape, so the scan cannot
pass by finding nothing.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

_TESTS = Path(__file__).resolve().parent

# The readers a timeout is read through, named once: the one shared reader of the
# repository, and the reader of each suite that starts processes of its own. A call
# counts bare or qualified with its module (`docker_stub.command_timeout()`).
READERS = (
    "answer_deadline_seconds",
    "call_timeout_seconds",
    "child_timeout_seconds",
    "command_timeout",
    "deadline_seconds",
    "read_positive_seconds",
    "stand_in_lifetime_seconds",
    "subprocess_timeout",
)

# The starts that wait for the child and carry `timeout`, and the ones that hand the
# child back running, which their module bounds another way.
_WAITING_STARTS = frozenset(
    {"call", "check_call", "check_output", "launch", "launch_bytes", "run"}
)
_UNWAITING_STARTS = frozenset({"Popen", "launch_background"})

# What ends a child a start did not wait for: the holder of `executable_support`, and
# the two methods of `Popen` that wait, each of which must run under a reader's
# timeout, and the lifetime reader a child that ends itself is built with.
_CHILD_HOLDER = "ended_at_exit"
_CHILD_WAIT_METHODS = frozenset({"wait", "communicate"})
_LIFETIME_READER = "stand_in_lifetime_seconds"

# The functions of `subprocess` that start a process.
_SUBPROCESS_STARTERS = frozenset({"call", "check_call", "check_output", "Popen", "run"})

_LAUNCHER_MODULE = "gd_kit.launch"


def _import_origins(tree: ast.Module) -> dict[str, str]:
    """What every name an import binds stands for: `{"sp": "subprocess"}` for
    `import subprocess as sp`, `{"run": "subprocess.run"}` for
    `from subprocess import run`, `{"background": "gd_kit.launch.launch_background"}`
    for the same import of the launcher, and `{"launch_module": "gd_kit.launch"}` for
    `from gd_kit import launch as launch_module`."""
    origins: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    origins[alias.asname] = alias.name
                else:
                    root = alias.name.split(".")[0]
                    origins[root] = root
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            for alias in node.names:
                origins[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return origins


def _starts(
    tree: ast.Module, origins: dict[str, str]
) -> list[tuple[ast.Call, str, str]]:
    """Every call that starts a process in the module, with the kind of the start (one
    of the two sets below) and the name to report it by.

    A start is `subprocess.<starter>` (through the alias the module imported the module
    by, or through a name `from subprocess import ...` bound), or a call of the
    launcher's `launch`, `launch_bytes` or `launch_background`, bare or through the
    module the import bound.
    """
    subprocess_modules = {
        name for name, origin in origins.items() if origin == "subprocess"
    }
    launcher_modules = {
        name for name, origin in origins.items() if origin == _LAUNCHER_MODULE
    }
    launcher_functions = {
        name
        for name, origin in origins.items()
        if origin
        in (
            f"{_LAUNCHER_MODULE}.{start}"
            for start in _WAITING_STARTS | _UNWAITING_STARTS
        )
    }
    found: list[tuple[ast.Call, str, str]] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        function = node.func
        if isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name):
            module = function.value.id
            if module in subprocess_modules and function.attr in _SUBPROCESS_STARTERS:
                found.append((node, function.attr, f"subprocess.{function.attr}"))
            elif module in launcher_modules and (
                function.attr in _WAITING_STARTS | _UNWAITING_STARTS
            ):
                found.append((node, function.attr, function.attr))
        elif isinstance(function, ast.Name):
            origin = origins.get(function.id, "")
            starter = origin.split(".", 1)[1] if "." in origin else ""
            if origin.startswith("subprocess.") and starter in _SUBPROCESS_STARTERS:
                found.append((node, starter, f"subprocess.{starter}"))
            elif function.id in launcher_functions:
                found.append((node, function.id, function.id))
    return found


def _enclosing_parameters(tree: ast.Module) -> dict[int, frozenset[str]]:
    """For every node of a function, the parameter names of that function."""
    parameters: dict[int, frozenset[str]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        names = frozenset(
            argument.arg
            for group in (node.args.posonlyargs, node.args.args, node.args.kwonlyargs)
            for argument in group
        )
        for inner in ast.walk(node):
            parameters[id(inner)] = names
    return parameters


def _names_bound_to_a_reader_reference(tree: ast.Module) -> set[str]:
    """The names the module assigns a reader itself to, at any level: the function
    `docker_stub.command_timeout` names, or one of `READERS` imported bare, so a call
    through such a name is a call of a reader."""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        value = node.value
        if value is None:
            continue
        if isinstance(value, ast.Attribute):
            reads = value.attr in READERS
        elif isinstance(value, ast.Name):
            reads = value.id in READERS
        else:
            reads = False
        if reads:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bound |= {target.id for target in targets if isinstance(target, ast.Name)}
    return bound


def _reader_functions(tree: ast.Module, bound: set[str]) -> set[str]:
    """The zero-argument functions of the module whose every `return` hands back a
    reader call, directly, through another reader of the module, or through a name
    bound to a reader."""
    returns_by_name: dict[str, list[ast.Call | None]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        if node.args.posonlyargs or node.args.args or node.args.kwonlyargs:
            continue
        returned: list[ast.Call | None] = []
        for inner in ast.walk(node):
            if isinstance(inner, ast.Return):
                returned.append(
                    inner.value if isinstance(inner.value, ast.Call) else None
                )
        if returned:
            returns_by_name[node.name] = returned
    readers: set[str] = set()
    while True:
        grown = {
            name
            for name, returned in returns_by_name.items()
            if name not in readers
            and all(
                value is not None
                and isinstance(value.func, ast.Name | ast.Attribute)
                and (
                    getattr(value.func, "attr", None) in READERS
                    or getattr(value.func, "id", None) in READERS
                    or getattr(value.func, "id", None) in readers
                    or getattr(value.func, "id", None) in bound
                )
                for value in returned
            )
        }
        if not grown:
            return readers
        readers |= grown


def _names_bound_to_readers(tree: ast.Module, reader_functions: set[str]) -> set[str]:
    """The names the module assigns a reader call to, at any level."""
    bound: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign | ast.AnnAssign):
            continue
        value = node.value
        reads = (
            value is not None
            and isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name | ast.Attribute)
            and (
                getattr(value.func, "attr", None) in READERS
                or getattr(value.func, "id", None) in READERS
                or getattr(value.func, "id", None) in reader_functions
            )
        )
        if reads:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            bound |= {target.id for target in targets if isinstance(target, ast.Name)}
    return bound


def _is_a_configured_timeout(
    value: ast.AST,
    reader_functions: set[str],
    bound_names: set[str],
    bound_references: set[str],
    parameters: frozenset[str] = frozenset(),
) -> bool:
    """Whether the `timeout` of a start that waits is read from configuration: a reader
    call (through the reader's own name, a name the module bound a reader to, or a
    reader the module defines), a name bound to a reader call, or the function's own
    parameter, whose caller reads it from the environment."""
    if isinstance(value, ast.Call):
        function = value.func
        if isinstance(function, ast.Attribute):
            return function.attr in READERS
        if isinstance(function, ast.Name):
            return (
                function.id in READERS
                or function.id in reader_functions
                or function.id in bound_references
            )
        return False
    if isinstance(value, ast.Name):
        return value.id in bound_names or value.id in parameters
    return False


def _names_a_lifetime(node: ast.Call) -> bool:
    """Whether the start's own arguments carry a lifetime read from configuration: a
    child built to end itself. The read may sit inside a call of its own, as
    `str(stand_in_lifetime_seconds())` does."""
    arguments = [*node.args, *(keyword.value for keyword in node.keywords)]
    return any(
        isinstance(inner, ast.Call)
        and isinstance(inner.func, ast.Name | ast.Attribute)
        and (
            getattr(inner.func, "attr", None) == _LIFETIME_READER
            or getattr(inner.func, "id", None) == _LIFETIME_READER
        )
        for argument in arguments
        for inner in ast.walk(argument)
    )


def _holds_a_child(tree: ast.Module) -> bool:
    """Whether the module hands a child to `ended_at_exit` anywhere: the holder whose
    own wait reads `child_timeout_seconds`."""
    return any(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name | ast.Attribute)
        and (
            getattr(node.func, "attr", None) == _CHILD_HOLDER
            or getattr(node.func, "id", None) == _CHILD_HOLDER
        )
        for node in ast.walk(tree)
    )


def _bounds_a_child_wait(
    tree: ast.Module,
    reader_functions: set[str],
    bound_names: set[str],
    bound_references: set[str],
    enclosing_parameters: dict[int, frozenset[str]],
) -> bool:
    """Whether the module ends a wait for a child a start did not wait for under a
    reader's timeout."""
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in _CHILD_WAIT_METHODS
        ):
            continue
        given = [keyword for keyword in node.keywords if keyword.arg == "timeout"]
        if not given:
            continue
        if _is_a_configured_timeout(
            given[0].value,
            reader_functions,
            bound_names,
            bound_references,
            enclosing_parameters.get(id(node), frozenset()),
        ):
            return True
    return False


def _problems(source: str) -> list[str]:
    """What is wrong with the starts of the module, or nothing."""
    tree = ast.parse(source)
    origins = _import_origins(tree)
    bound_references = _names_bound_to_a_reader_reference(tree)
    reader_functions = _reader_functions(tree, bound_references)
    bound_names = _names_bound_to_readers(tree, reader_functions)
    enclosing_parameters = _enclosing_parameters(tree)
    holds_a_child = _holds_a_child(tree)
    bounds_a_wait = _bounds_a_child_wait(
        tree, reader_functions, bound_names, bound_references, enclosing_parameters
    )
    problems: list[str] = []
    for call, kind, name in _starts(tree, origins):
        if kind in _WAITING_STARTS:
            given = [keyword for keyword in call.keywords if keyword.arg == "timeout"]
            if not given:
                problems.append(f"line {call.lineno}: {name} has no timeout")
                continue
            if not _is_a_configured_timeout(
                given[0].value,
                reader_functions,
                bound_names,
                bound_references,
                enclosing_parameters.get(id(call), frozenset()),
            ):
                problems.append(
                    f"line {call.lineno}: {name} has a timeout that is not read "
                    "through " + " or ".join(READERS)
                )
            continue
        if not (holds_a_child or bounds_a_wait or _names_a_lifetime(call)):
            problems.append(
                f"line {call.lineno}: {name} starts a child it does not wait for, "
                "and no wait of the module ends under a reader's timeout; hold the "
                "child with executable_support.ended_at_exit, or wait for it under a "
                "timeout read through " + " or ".join(READERS)
            )
    return problems


def _module_names() -> list[str]:
    """Every module under `tests/`, in order; the scan reads them all."""
    return sorted(path.name for path in _TESTS.glob("*.py"))


@pytest.mark.parametrize("name", _module_names())
def test_every_process_a_module_starts_has_a_configured_timeout(name: str) -> None:
    source = (_TESTS / name).read_text(encoding="utf-8")

    assert _problems(source) == []


@pytest.mark.parametrize(
    "source",
    [
        "from gd_kit.launch import launch\n"
        "launch(['true'], timeout=child_timeout_seconds())",
        "from gd_kit.launch import launch_bytes\n"
        "launch_bytes(['true'], input=b'', timeout=child_timeout_seconds())",
        "import subprocess\n"
        "def run_it(timeout):\n"
        "    return subprocess.run(['true'], timeout=timeout)",
        "import subprocess\n"
        "seconds = read_positive_seconds('X', 60.0)\n"
        "subprocess.run(['true'], timeout=seconds)",
        "import subprocess\n"
        "def _timeout():\n"
        "    return read_positive_seconds('X', 60.0)\n"
        "subprocess.run(['true'], timeout=_timeout())",
        "import subprocess\nimport docker_stub\n"
        "subprocess.run(['true'], timeout=docker_stub.command_timeout())",
        "import subprocess\n"
        "from devcontainer_config import hostprobe\n"
        "reader = hostprobe.read_positive_seconds\n"
        "subprocess.run(['true'], timeout=reader('X', 60.0))",
        "import subprocess\nimport importlib\n"
        "def _timeout_seconds():\n"
        "    hostprobe = importlib.import_module('devcontainer_config.hostprobe')\n"
        "    reader = hostprobe.read_positive_seconds\n"
        "    return reader('X', 60.0)\n"
        "subprocess.run(['true'], timeout=_timeout_seconds())",
        "import subprocess\n"
        "subprocess.Popen(['true'])\n"
        "subprocess.Popen(['true']).communicate(timeout=command_timeout())",
        "import subprocess\n"
        "from executable_support import ended_at_exit\n"
        "ended_at_exit(subprocess.Popen(['true']))",
        "import subprocess\n"
        "from command_wait_support import stand_in_lifetime_seconds\n"
        "subprocess.Popen(['true', str(stand_in_lifetime_seconds())])",
    ],
    ids=[
        "launch",
        "launch-bytes",
        "parameter",
        "bound-name",
        "module-reader",
        "qualified-reader",
        "reader-reference",
        "deferred-reader",
        "bounded-communicate",
        "held-child",
        "self-ending-child",
    ],
)
def test_the_scan_leaves_a_configured_start_alone(source: str) -> None:
    assert _problems(source) == []


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\nsubprocess.run(['true'])",
        "import subprocess\nsubprocess.run(['true'], timeout=60)",
        "import subprocess\nseconds = 60\nsubprocess.run(['true'], timeout=seconds)",
        "import subprocess\ndef f(options):\n    subprocess.run(['true'], **options)",
        "from gd_kit.launch import launch\nlaunch(['true'])",
        "from gd_kit.launch import launch_bytes\nlaunch_bytes(['true'], input=b'')",
        "import subprocess\nsubprocess.Popen(['true'])",
        "from gd_kit.launch import launch_background\nlaunch_background(['true'])",
        "import subprocess\n"
        "def f():\n"
        "    return 60\n"
        "subprocess.run(['true'], timeout=f())",
    ],
    ids=[
        "no-timeout",
        "number",
        "number-in-a-name",
        "forwarding",
        "launch-no-timeout",
        "launch-bytes-no-timeout",
        "popen",
        "launch-background",
        "constant-reader",
    ],
)
def test_the_scan_flags_a_start_that_is_not_configured(source: str) -> None:
    assert _problems(source) != []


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


def test_the_modules_the_scan_reads_start_processes_for_it() -> None:
    waiting = 0
    unwaiting = 0
    for path in sorted(_TESTS.glob("*.py")):
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source)
        for _call, kind, _name in _starts(tree, _import_origins(tree)):
            if kind in _WAITING_STARTS:
                waiting += 1
            else:
                unwaiting += 1

    assert waiting > 0, "the suite starts no process that waits, so the scan is idle"
    assert unwaiting > 0, (
        "the suite starts no child it does not wait for, so the half of the scan that "
        "bounds their waits is idle"
    )
