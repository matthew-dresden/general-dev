"""A process is started in one place, `gd_kit.launch`, and the modules that still start
their own are named in one list.

A module that imports `subprocess` has a way to start a process of its own, with a bare
name looked up by the operating system and no look at its arguments. The launcher is the
one module that is meant to import it. The modules below it, each of which imports
`subprocess` for a process the launcher does not yet start or for a type, are listed
once, with why. A change that moves one of them to the launcher takes its entry out of
the list, and the test fails on an entry whose module has already moved, so the list
cannot go on naming modules that no longer import it. The list can only shrink: a test
pins the most entries it may hold, and a change that removes one lowers the number.

`import subprocess` is one way to start a process. The others are searched for by name
in the same tracked Python: `os.system`, `os.popen`, `os.exec*`, `os.fexecve`,
`os.spawn*`, `os.posix_spawn*`, `os.fork*`, `asyncio.create_subprocess_*` (also through
the `asyncio.subprocess` chain), an event loop's `subprocess_exec` and
`subprocess_shell`, `pty.spawn` and `pty.fork`, an import of `multiprocessing`,
`ctypes`, `posix` or `_posixsubprocess`, an import of `subprocess` by a name that is a
literal, and the `subprocess` module reached by way of another module (`from
gd_kit.launch import subprocess`, `launch.subprocess`), since the launcher imports it.
The `Popen` the launcher hands on is the same reach: it starts a process when called,
with no look at the command, so a name that stands for it may annotate and nothing
more. A call, a subclass, a copy of it or a method of it is found, whatever the import
that brought it. None occurs in the tracked Python today, so the test asks for none. A
module that needs one starts the process with `gd_kit.launch`, or the change that adds
it says why in a list of its own, as the one above does.

The scans read the tracked Python outside `tests/` as syntax and read names, not
values. What a program computes is out of their sight: `getattr` on a module,
`globals()`, `vars(os)`, `sys.modules`, a name built for `importlib`, `getattr` on the
launcher for `Popen`. Bandit flags `eval` and `exec` of a string. A further set of cases
feeds each detector the forms it must find and the ones it must leave alone, so a scan
cannot pass by finding nothing.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from ast_support import annotation_node_ids
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files

_TIMEOUT_ENV_VAR = "ONE_LAUNCHER_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_LAUNCHER = "packages/gd-kit/src/gd_kit/launch.py"

_SCRIPTS = ".claude/plugins/devcontainer/scripts/devcontainer_config"

# The most entries `_START_THEIR_OWN` may hold. A change that takes a module out of the
# list lowers this number with it, and nothing raises it.
_MOST_THAT_MAY_IMPORT = 8

# The modules that still import `subprocess`, and why. Taking a module out of this list
# is part of the change that moves its starts to `gd_kit.launch`.
_START_THEIR_OWN: dict[str, str] = {
    f"{_SCRIPTS}/certs.py": "the certificate commands start their own processes",
    f"{_SCRIPTS}/instance_ops.py": "the instance commands start their own processes",
    f"{_SCRIPTS}/state_store.py": (
        "annotations only, it starts nothing: its runner is `instance_ops`'s"
    ),
    f"{_SCRIPTS}/state_store_gcp.py": (
        "annotations only, it starts nothing: its runner is `instance_ops`'s"
    ),
    f"{_SCRIPTS}/workspace_guard.py": (
        "it uses the standard library alone, and a test pins that"
    ),
    ".claude/hooks/deny_bypass.py": (
        "it runs from a bare `python3` and cannot import the kit"
    ),
    ".devcontainer/resmon-disks.py": (
        "it is a program of its own inside the container and cannot import the kit"
    ),
    "provider/azure/modules/compute/gd-relay-listener.py": (
        "it is shipped to a VM that has the standard library alone"
    ),
}


def _imports_subprocess(source: str) -> bool:
    """Whether `source` imports `subprocess`, in any form and at any depth."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[0] == "subprocess" for alias in node.names
        ):
            return True
        if (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module is not None
            and node.module.split(".")[0] == "subprocess"
        ):
            return True
    return False


# What starts a process when it is called or when it is the module imported: the
# functions of `os` that run a program or fork, the two of `asyncio` (also by the
# `asyncio.subprocess` chain) and the two of `pty` that do, the modules that run a
# program or a function in another process, and the modules that hold the system calls
# under those (`posix` has `os`'s functions under their own names).
_STARTING_FUNCTIONS = re.compile(
    r"os\.(system|popen|fork|forkpty|posix_spawnp?|fexecve"
    r"|exec(l|le|lp|lpe|v|ve|vp|vpe)|spawn(l|le|lp|lpe|v|ve|vp|vpe))"
    r"|asyncio\.(subprocess\.)?create_subprocess_(exec|shell)"
    r"|pty\.(spawn|fork)"
)
_STARTING_MODULES = frozenset(
    {"multiprocessing", "ctypes", "posix", "_posixsubprocess"}
)

# The methods of an event loop that start a process, whatever the loop is named.
_STARTING_ATTRIBUTES = frozenset({"subprocess_exec", "subprocess_shell"})

# The functions that import a module by a name given as text.
_IMPORTING_BY_NAME = frozenset({"importlib.import_module", "__import__"})

# The class the launcher hands on, which starts a process when it is called. It is a
# type to annotate with; a call, a subclass or a copy of it is a start that skips what
# `launch_background` looks at in a command.
_LAUNCHER_POPEN = "gd_kit.launch.Popen"


def _relative_launcher_origin(node: ast.ImportFrom, name: str) -> str | None:
    """What `name` stands for when a relative import takes it from the launcher: `Popen`
    of `from .launch import Popen`, and `launch` of `from . import launch`; `None` for
    any other relative import."""
    if node.module == "launch":
        return f"gd_kit.launch.{name}"
    if node.module is None and name == "launch":
        return "gd_kit.launch"
    return None


def _origins(tree: ast.AST) -> dict[str, str]:
    """What every name an import binds stands for: `{"o": "os"}` for `import os as o`
    and `{"system": "os.system"}` for `from os import system`. A relative import is
    read only when it takes the launcher or a name from it."""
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
        elif isinstance(node, ast.ImportFrom) and node.level > 0:
            for alias in node.names:
                origin = _relative_launcher_origin(node, alias.name)
                if origin is not None:
                    origins[alias.asname or alias.name] = origin
    return origins


def _resolved(node: ast.AST, origins: dict[str, str]) -> str | None:
    """The dotted name a name or an attribute chain stands for, with the head read
    through the imports; `None` for anything else, such as the result of a call."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(origins.get(node.id, node.id))
    return ".".join(reversed(parts))


def _starting_imports(node: ast.Import | ast.ImportFrom) -> set[str]:
    """What an import statement brings in that starts a process: a module of
    `_STARTING_MODULES` or `asyncio.subprocess`, written `import <module>`, and a name
    `subprocess` taken from a module that is not `subprocess` (the launcher holds one,
    since it imports the module), written `from <module> import subprocess`."""
    found: set[str] = set()
    if isinstance(node, ast.Import):
        modules = [alias.name for alias in node.names]
    elif node.level == 0 and node.module:
        modules = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
    else:
        modules = []
    for module in modules:
        root = module.split(".")[0]
        if root in _STARTING_MODULES:
            found.add(f"import {root}")
        if module == "asyncio.subprocess" or module.startswith("asyncio.subprocess."):
            found.add("import asyncio.subprocess")
    if (
        isinstance(node, ast.ImportFrom)
        and (node.module or "").split(".")[0] != "subprocess"
        and any(alias.name == "subprocess" for alias in node.names)
    ):
        found.add(f"from {'.' * node.level}{node.module or ''} import subprocess")
    return found


def _launcher_popen_uses(tree: ast.AST, origins: dict[str, str]) -> set[str]:
    """`{"gd_kit.launch.Popen"}` when `tree` uses the class the launcher hands on for
    anything but a type, and the empty set when it does not.

    A name that stands for it, by any import of the launcher, is a type in an annotation
    and in `Popen[bytes]` written as a value (a type alias). Called, subclassed, copied,
    handed to another function or reached for a method, it is a start that no argument
    check stands in front of. `Popen[bytes](...)` and `class Q(Popen[bytes])` are a call
    and a subclass as well.
    """
    started = {
        id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
    } | {
        id(base)
        for node in ast.walk(tree)
        if isinstance(node, ast.ClassDef)
        for base in node.bases
    }
    subscripted = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Subscript) and id(node) not in started
    }
    types_only = annotation_node_ids(tree) | subscripted
    return {
        _LAUNCHER_POPEN
        for node in ast.walk(tree)
        if isinstance(node, ast.Name | ast.Attribute)
        and _resolved(node, origins) == _LAUNCHER_POPEN
        and id(node) not in types_only
    }


def _other_starts(source: str) -> set[str]:
    """Every way `source` starts a process other than by importing `subprocess`.

    Each is a dotted name (`os.system`, `os.execv`, `asyncio.create_subprocess_exec`),
    an `import` of a module that runs programs (`import ctypes`), a method of an event
    loop (`.subprocess_exec`), the `subprocess` module reached by way of another module
    (`gd_kit.launch.subprocess`), an import of `subprocess` by a name that is text
    (`importlib.import_module("subprocess")`), or the `Popen` the launcher hands on used
    for more than a type (`gd_kit.launch.Popen`). It reads names, not values: what is
    computed (`getattr`, `vars(os)`, `sys.modules`, a name built for `importlib`) is
    out of its sight.
    """
    tree = ast.parse(source)
    origins = _origins(tree)
    found: set[str] = _launcher_popen_uses(tree, origins)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import | ast.ImportFrom):
            found |= _starting_imports(node)
        elif isinstance(node, ast.Name | ast.Attribute):
            dotted = _resolved(node, origins)
            if dotted is not None and _STARTING_FUNCTIONS.fullmatch(dotted):
                found.add(dotted)
            if isinstance(node, ast.Attribute):
                if node.attr in _STARTING_ATTRIBUTES:
                    found.add(f".{node.attr}")
                if node.attr == "subprocess":
                    found.add(dotted or ".subprocess")
        if isinstance(node, ast.Call) and node.args:
            callee = _resolved(node.func, origins)
            first = node.args[0]
            if (
                callee in _IMPORTING_BY_NAME
                and isinstance(first, ast.Constant)
                and isinstance(first.value, str)
                and first.value.split(".")[0] == "subprocess"
            ):
                found.add(f'{callee}("subprocess")')
    return found


def _tracked_python() -> tuple[Path, list[str]]:
    """The checkout root and the tracked Python outside `tests/`, relative to it."""
    root = find_root(Path(__file__).resolve().parent)
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    names = tracked_files(root, "*.py", timeout=timeout)
    assert names, f"git lists no tracked Python in {root}"
    return root, [name for name in names if not name.startswith("tests/")]


def _importers() -> set[str]:
    """The tracked Python outside `tests/` that imports `subprocess`."""
    root, names = _tracked_python()
    return {
        name
        for name in names
        if _imports_subprocess((root / name).read_text(encoding="utf-8"))
    }


def _other_ways() -> set[tuple[str, str]]:
    """Each (path, what) of a way other than `import subprocess` that the tracked Python
    outside `tests/` starts a process."""
    root, names = _tracked_python()
    return {
        (name, what)
        for name in names
        for what in _other_starts((root / name).read_text(encoding="utf-8"))
    }


def test_only_the_launcher_and_the_listed_modules_import_subprocess() -> None:
    importers = _importers()

    unlisted = sorted(importers - {_LAUNCHER, *_START_THEIR_OWN})
    assert unlisted == [], (
        "start the process with `gd_kit.launch.launch` (or `launch_bytes`, or "
        "`launch_background` for one that is not waited for) and import "
        "`CompletedProcess`, `Popen`, `TimeoutExpired` and the pipe constants from "
        f"it: {unlisted}"
    )


def test_the_launcher_imports_subprocess() -> None:
    assert _LAUNCHER in _importers()


def test_every_listed_module_still_imports_subprocess() -> None:
    moved = sorted(set(_START_THEIR_OWN) - _importers())

    assert moved == [], (
        "these modules no longer import `subprocess`; remove them from the list: "
        f"{moved}"
    )


def test_the_list_of_modules_that_import_subprocess_only_shrinks() -> None:
    assert len(_START_THEIR_OWN) <= _MOST_THAT_MAY_IMPORT, (
        "a module does not go on this list; start its process with `gd_kit.launch`. "
        "A change that takes a module off lowers `_MOST_THAT_MAY_IMPORT` with it"
    )


def test_no_module_starts_a_process_in_a_way_other_than_importing_subprocess() -> None:
    found = sorted(_other_ways())

    assert found == [], (
        "start the process with `gd_kit.launch.launch` (or `launch_bytes`, or "
        "`launch_background` for one that is not waited for); the `Popen` it hands "
        f"on is for annotations: {found}"
    )


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("import os\nos.system('a')", {"os.system"}),
        ("import os\nos.popen('a')", {"os.popen"}),
        ("import os\nos.posix_spawn('a', ['a'], {})", {"os.posix_spawn"}),
        ("import os\nos.posix_spawnp('a', ['a'], {})", {"os.posix_spawnp"}),
        ("import os\nos.execvp('a', ['a'])", {"os.execvp"}),
        ("import os\nos.execle('a', 'a', {})", {"os.execle"}),
        ("import os\nos.spawnlp(os.P_WAIT, 'a', 'a')", {"os.spawnlp"}),
        ("import os\nos.spawnvpe(os.P_WAIT, 'a', ['a'], {})", {"os.spawnvpe"}),
        ("import os\nos.fork()", {"os.fork"}),
        ("import os\nos.forkpty()", {"os.forkpty"}),
        ("import os as o\no.system('a')", {"os.system"}),
        ("from os import system\nsystem('a')", {"os.system"}),
        ("from os import execv as go\ngo('a', [])", {"os.execv"}),
        (
            "import asyncio\nasyncio.create_subprocess_exec('a')",
            {"asyncio.create_subprocess_exec"},
        ),
        (
            "import asyncio\nasyncio.create_subprocess_shell('a')",
            {"asyncio.create_subprocess_shell"},
        ),
        (
            "from asyncio import create_subprocess_exec as c\nc('a')",
            {"asyncio.create_subprocess_exec"},
        ),
        ("import asyncio.subprocess", {"import asyncio.subprocess"}),
        (
            "from asyncio import subprocess",
            {"import asyncio.subprocess", "from asyncio import subprocess"},
        ),
        ("from asyncio.subprocess import PIPE", {"import asyncio.subprocess"}),
        (
            "import asyncio\nasyncio.subprocess.create_subprocess_exec('a')",
            {"asyncio.subprocess", "asyncio.subprocess.create_subprocess_exec"},
        ),
        (
            "from asyncio import subprocess\nsubprocess.create_subprocess_shell('a')",
            {
                "import asyncio.subprocess",
                "from asyncio import subprocess",
                "asyncio.subprocess.create_subprocess_shell",
            },
        ),
        (
            "import asyncio\nasyncio.get_running_loop().subprocess_exec(f, 'a')",
            {".subprocess_exec"},
        ),
        (
            "import asyncio\nloop = asyncio.new_event_loop()\n"
            "loop.subprocess_shell(f, 'a')",
            {".subprocess_shell"},
        ),
        (
            "from gd_kit.launch import subprocess\nsubprocess.run(['a'])",
            {"from gd_kit.launch import subprocess"},
        ),
        (
            "from gd_kit import launch\nlaunch.subprocess.run(['a'])",
            {"gd_kit.launch.subprocess"},
        ),
        (
            "import gd_kit.launch\ngd_kit.launch.subprocess.Popen(['a'])",
            {"gd_kit.launch.subprocess"},
        ),
        (
            "from .launch import subprocess\nsubprocess.run(['a'])",
            {"from .launch import subprocess"},
        ),
        (
            "import importlib\n"
            "importlib.import_module('gd_kit.launch').subprocess.Popen(['a'])",
            {".subprocess"},
        ),
        ("import os\nos.fexecve(0, ['a'], {})", {"os.fexecve"}),
        ("import posix\nposix.system('a')", {"import posix"}),
        ("from posix import system\nsystem('a')", {"import posix"}),
        ("import _posixsubprocess", {"import _posixsubprocess"}),
        ("import pty\npty.spawn(['a'])", {"pty.spawn"}),
        ("import pty\npty.fork()", {"pty.fork"}),
        ("import multiprocessing", {"import multiprocessing"}),
        ("import multiprocessing.pool", {"import multiprocessing"}),
        ("from multiprocessing import Process", {"import multiprocessing"}),
        ("import ctypes", {"import ctypes"}),
        ("from ctypes import CDLL", {"import ctypes"}),
        (
            "import importlib\nimportlib.import_module('subprocess')",
            {'importlib.import_module("subprocess")'},
        ),
        (
            "from importlib import import_module\nimport_module('subprocess')",
            {'importlib.import_module("subprocess")'},
        ),
        ("__import__('subprocess')", {'__import__("subprocess")'}),
        ("def f():\n    import os\n    return os.system\n", {"os.system"}),
        (
            "from gd_kit.launch import Popen\nPopen('ls | wc', shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit.launch import Popen as P\nP(['ls'], shell=True, env={})\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit import launch\nlaunch.Popen('ls', shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "import gd_kit.launch\ngd_kit.launch.Popen(['a'])\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "import gd_kit.launch as run\nrun.Popen(['a'], shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit.launch import Popen\nclass Q(Popen):\n    pass\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit.launch import Popen\nPopen[bytes](['a'], shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit.launch import Popen\nclass Q(Popen[bytes]):\n    pass\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit.launch import Popen\nP = Popen\nP(['a'], shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "import functools\nfrom gd_kit.launch import Popen\n"
            "functools.partial(Popen, shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit.launch import Popen\nPopen.__init__(child, ['a'])\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit.launch import Popen\n"
            "def f(argv):\n    return Popen(argv, shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from gd_kit.launch import Popen\n"
            "def f(child: Popen[bytes]) -> Popen[bytes]:\n"
            "    return Popen(['a'], shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from .launch import Popen\nPopen(['a'], shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
        (
            "from . import launch\nlaunch.Popen(['a'], shell=True)\n",
            {"gd_kit.launch.Popen"},
        ),
    ],
    ids=[
        "os-system",
        "os-popen",
        "os-posix-spawn",
        "os-posix-spawnp",
        "os-exec-vp",
        "os-exec-le",
        "os-spawn-lp",
        "os-spawn-vpe",
        "os-fork",
        "os-forkpty",
        "os-under-an-alias",
        "a-name-taken-from-os",
        "a-name-taken-from-os-with-an-alias",
        "asyncio-exec",
        "asyncio-shell",
        "asyncio-name-taken-with-an-alias",
        "import-asyncio-subprocess",
        "from-asyncio-import-subprocess",
        "from-asyncio-subprocess-import",
        "asyncio-subprocess-attribute-chain",
        "asyncio-subprocess-name-taken-from-asyncio",
        "loop-subprocess-exec",
        "loop-subprocess-shell",
        "the-launchers-own-subprocess-name",
        "the-launchers-subprocess-attribute",
        "the-launchers-subprocess-attribute-by-package",
        "the-launchers-own-subprocess-name-relative",
        "the-launchers-subprocess-attribute-of-a-call",
        "os-fexecve",
        "import-posix",
        "from-posix",
        "import-posixsubprocess",
        "pty-spawn",
        "pty-fork",
        "import-multiprocessing",
        "import-a-multiprocessing-module",
        "from-multiprocessing",
        "import-ctypes",
        "from-ctypes",
        "import-module-by-name",
        "import-module-taken-from-importlib",
        "dunder-import",
        "a-reference-that-is-not-called",
        "the-launchers-popen-called",
        "the-launchers-popen-called-under-an-alias",
        "the-launchers-popen-by-attribute",
        "the-launchers-popen-by-package",
        "the-launchers-popen-by-an-aliased-module",
        "a-subclass-of-the-launchers-popen",
        "the-launchers-popen-subscripted-and-called",
        "a-subclass-of-the-launchers-popen-subscripted",
        "a-copy-of-the-launchers-popen",
        "the-launchers-popen-handed-to-partial",
        "a-method-of-the-launchers-popen",
        "the-launchers-popen-called-in-a-function",
        "the-launchers-popen-called-where-it-also-annotates",
        "the-launchers-popen-taken-by-a-relative-import",
        "the-launchers-popen-by-attribute-of-a-relative-import",
    ],
)
def test_the_scan_finds_every_other_way_to_start_a_process(
    source: str, found: set[str]
) -> None:
    assert _other_starts(source) == found


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.environ.get('A')\nos.path.join('a', 'b')\nos.getcwd()\n",
        "import asyncio\nasyncio.run(main())\n",
        "from gd_kit.launch import launch\nlaunch(['a'])\n",
        "import importlib\nimportlib.import_module('json')\n",
        "x = __import__('json')\n",
        "import os\nx = 'os.system'\n# os.fork()\n",
        "import multiprocessing_support\nimport ctypes_helpers\n",
        "def system():\n    pass\nsystem()\n",
        "from . import ctypes\n",
        "import asyncio\nloop = asyncio.new_event_loop()\n"
        "loop.run_until_complete(main())\n",
        "class Holder:\n    subprocess_runner = None\n\nHolder().subprocess_runner\n",
        "import posixpath\nposixpath.join('a', 'b')\n",
        "from gd_kit import launch\nlaunch.launch(['a'])\nlaunch.launch_bytes(['a'])\n",
        "from gd_kit.launch import CompletedProcess, TimeoutExpired\n",
        "from gd_kit.launch import DEVNULL, PIPE, STDOUT, Popen, launch_background\n"
        "launch_background(['a'], stdout=PIPE, stderr=STDOUT, stdin=DEVNULL)\n",
        "from gd_kit.launch import Popen\n"
        "def f(child: Popen[bytes], other: Popen) -> Popen[bytes]:\n"
        "    held: Popen[bytes] | None = None\n"
        "    return child\n",
        "from collections.abc import Callable\nfrom gd_kit.launch import Popen\n"
        "Launcher = Callable[[list[str]], Popen[bytes]]\n",
        "from collections.abc import Callable\nfrom gd_kit.launch import Popen\n"
        "Launcher = Callable[[list[str]], 'Popen[bytes]']\n",
        "from .launch import Popen\ndef f(child: Popen[bytes]) -> None:\n    pass\n",
        "from elsewhere import Popen\nPopen(['a'])\n",
        "class Popen:\n    pass\n\n\nPopen()\n",
        "from gd_kit import launch\n"
        "launch.launch_background(['a'], stdout=launch.PIPE, stdin=launch.DEVNULL)\n",
    ],
    ids=[
        "os-that-starts-nothing",
        "asyncio-that-starts-nothing",
        "the-launcher",
        "another-module-by-name",
        "dunder-import-of-another-module",
        "text-and-comment",
        "longer-names",
        "a-function-named-like-one",
        "relative-import",
        "an-event-loop-that-starts-nothing",
        "an-attribute-named-subprocess-runner",
        "posixpath-is-not-posix",
        "the-launchers-functions",
        "the-launchers-types",
        "the-launchers-start-that-does-not-wait",
        "the-launchers-popen-in-annotations",
        "the-launchers-popen-in-a-type-alias",
        "the-launchers-popen-in-a-text-annotation",
        "the-launchers-popen-in-an-annotation-by-a-relative-import",
        "a-popen-of-another-module",
        "a-class-named-like-it",
        "the-launchers-constants-by-attribute",
    ],
)
def test_the_scan_leaves_what_does_not_start_a_process_alone(source: str) -> None:
    assert _other_starts(source) == set()


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess",
        "import subprocess as sp",
        "import os, subprocess",
        "from subprocess import run",
        "from subprocess import CompletedProcess as Done",
        "def f():\n    import subprocess\n",
        "if TYPE_CHECKING:\n    import subprocess\n",
        "try:\n    from subprocess import Popen\nexcept ImportError:\n    pass\n",
    ],
    ids=[
        "plain",
        "alias",
        "among-others",
        "from",
        "from-alias",
        "in-function",
        "type-checking",
        "in-try",
    ],
)
def test_the_scan_finds_every_form_of_the_import(source: str) -> None:
    assert _imports_subprocess(source)


@pytest.mark.parametrize(
    "source",
    [
        "import os",
        "from gd_kit.launch import CompletedProcess",
        "import subprocess_support",
        "from subprocess_support import run",
        "# import subprocess\nx = 'import subprocess'\n",
        "from . import subprocess",
    ],
    ids=[
        "other-module",
        "the-launcher",
        "a-longer-name",
        "from-a-longer-name",
        "comment-and-string",
        "relative",
    ],
)
def test_the_scan_leaves_what_is_not_the_import_alone(source: str) -> None:
    assert not _imports_subprocess(source)
