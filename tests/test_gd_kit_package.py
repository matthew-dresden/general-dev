"""`packages/gd-kit` is a small package another repository can install on its own.

The kit holds the release and repository tooling this repository shares with others, so
it must stand alone: it declares no dependency, imports only the standard library and
itself, and carries what `pip install "gd-kit @
git+https://github.com/<owner>/<repo>@<tag>#subdirectory=packages/gd-kit"` needs to
build it (a build backend, the `src` layout and a README). This repository does not
install it; it reaches the source through `PYTHONPATH`, so these cases are what keep the
package installable without a build step in the suite.
"""

from __future__ import annotations

import ast
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from ast_support import annotation_node_ids
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files

_TIMEOUT_ENV_VAR = "GD_KIT_PACKAGE_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_EXPECTED_MODULES = (
    "conventional",
    "coverage_shards",
    "executables",
    "gitcmd",
    "github_settings",
    "githooks",
    "launch",
    "nesting",
    "release",
    "runner",
    "secrets_scan",
    "semver",
    "shards",
)


def _package() -> Path:
    return find_root(Path(__file__).resolve().parent) / "packages" / "gd-kit"


def _source() -> Path:
    return _package() / "src" / "gd_kit"


def _project() -> dict[str, Any]:
    parsed = tomllib.loads((_package() / "pyproject.toml").read_text(encoding="utf-8"))
    return parsed


def _modules() -> list[Path]:
    """Every module of the kit, the modules of its `profile` package included."""
    return sorted(_source().rglob("*.py"))


def _imported_top_level_names(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return names


def test_the_distribution_is_named_gd_kit() -> None:
    assert _project()["project"]["name"] == "gd-kit"


def test_the_package_declares_no_runtime_dependency() -> None:
    assert _project()["project"]["dependencies"] == []
    assert "optional-dependencies" not in _project()["project"]


def test_the_package_names_a_python_floor_this_repository_meets() -> None:
    requires = _project()["project"]["requires-python"]

    assert requires.startswith(">=3.")
    floor = tuple(int(part) for part in requires.removeprefix(">=").split("."))
    assert sys.version_info[: len(floor)] >= floor


def test_the_package_names_a_build_backend_so_pip_can_install_it() -> None:
    build_system = _project()["build-system"]

    assert build_system["build-backend"]
    assert build_system["requires"]


def test_the_wheel_packages_the_source_layout_directory() -> None:
    project = _project()
    packages = project["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]

    assert packages == ["src/gd_kit"]
    assert (_package() / packages[0]).is_dir()


def test_the_project_has_a_readme_and_the_package_is_typed() -> None:
    assert (_package() / "README.md").read_text(encoding="utf-8").strip()
    assert (_source() / "py.typed").is_file()
    assert (_source() / "__init__.py").is_file()


@pytest.mark.parametrize("module", _EXPECTED_MODULES)
def test_the_kit_carries_the_module(module: str) -> None:
    assert (_source() / f"{module}.py").is_file()


# The `profile` package: the schema, the validator, the pure renderers and the command
# line.
_PROFILE_MODULES = (
    "__init__",
    "__main__",
    "cli",
    "fields",
    "loader",
    "model",
    "redaction",
    "render_agents",
    "render_aws",
    "render_git",
    "secret_entry",
    "state",
    "validate",
)


@pytest.mark.parametrize("module", _PROFILE_MODULES)
def test_the_kit_carries_the_profile_module(module: str) -> None:
    assert (_source() / "profile" / f"{module}.py").is_file()


def test_the_checks_below_read_the_profile_package_too() -> None:
    names = {str(module.relative_to(_source())) for module in _modules()}

    assert {f"profile/{module}.py" for module in _PROFILE_MODULES} <= names


def test_the_kit_imports_only_the_standard_library_and_itself() -> None:
    allowed = set(sys.stdlib_module_names) | {"gd_kit"}
    offenders: dict[str, list[str]] = {}
    for module in _modules():
        foreign = sorted(_imported_top_level_names(module) - allowed)
        if foreign:
            offenders[module.name] = foreign

    assert offenders == {}


def test_the_kit_does_not_reach_back_into_this_repository() -> None:
    for module in _modules():
        text = module.read_text(encoding="utf-8")
        assert "devcontainer_config" not in text, module.name
        assert "general-dev" not in text, module.name


def test_no_tracked_file_of_the_package_names_a_consumer() -> None:
    """The earlier marker line of a consumer's hooks is the caller's to pass, so the kit
    holds no consumer name in a module, a document, a test data file or the manifest."""
    root = find_root(Path(__file__).resolve().parent)
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    names = tracked_files(root, "packages/gd-kit", timeout=timeout)

    holders = [
        name
        for name in names
        if "devcontainer_config" in (root / name).read_text(encoding="utf-8")
    ]

    assert names, "git lists no tracked file under packages/gd-kit"
    assert holders == []


def test_the_description_names_each_kind_of_tooling_the_kit_holds() -> None:
    description = str(_project()["project"]["description"])

    for kind in (
        "semver",
        "tagging",
        "secret scanning",
        "git hooks",
        "GitHub settings",
    ):
        assert kind in description, kind
    assert "container profiles" in description


def test_the_readme_says_how_to_pin_the_kit_from_another_repository() -> None:
    readme = (_package() / "README.md").read_text(encoding="utf-8")

    assert "pip install" in readme
    assert "git+https://github.com/" in readme
    assert "#subdirectory=packages/gd-kit" in readme


def _names_bound_to_the_module(tree: ast.AST, modules: set[str]) -> dict[str, str]:
    """Each name an assignment binds to a member of `subprocess`, with the member.

    `Popen = subprocess.Popen` binds `Popen`, which then starts a process as
    `subprocess.Popen(...)` does, with no `subprocess` written at the call.
    """
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Attribute)
            and isinstance(node.value.value, ast.Name)
            and node.value.value.id in modules
        ):
            bound.update(
                {
                    target.id: node.value.attr
                    for target in node.targets
                    if isinstance(target, ast.Name)
                }
            )
    return bound


def _subprocess_callees(source: str) -> list[str]:
    """The callee of every call in `source` made through `subprocess`, as it is spelled.

    A call counts whatever the member of the module it names (`run`, `Popen`,
    `check_output`, `call`) and however the module is imported: `subprocess.run`, an
    alias of it (`sp.run`), a name taken from it (`from subprocess import Popen`,
    `Popen(...)`) or a name the source binds to a member (`Popen = subprocess.Popen`,
    `Popen(...)`).
    """
    tree = ast.parse(source)
    modules: set[str] = set()
    members: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name == "subprocess"
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module == "subprocess"
        ):
            members.update(alias.asname or alias.name for alias in node.names)
    members.update(_names_bound_to_the_module(tree, modules))
    callees = [
        ast.unparse(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)
    ]
    return [
        callee
        for callee in callees
        if callee.split(".")[0] in modules or callee in members
    ]


# What the launcher calls through `subprocess`, and everything it takes from the module:
# `Popen` is taken twice, once to hand the type on and once for the call of the start
# that does not wait.
_LAUNCHER_CALLEES = ["subprocess.Popen", "subprocess.run"]
_LAUNCHER_READS = [
    "CompletedProcess",
    "DEVNULL",
    "PIPE",
    "Popen",
    "Popen",
    "STDOUT",
    "TimeoutExpired",
    "run",
]


def _launcher_source() -> str:
    (launcher,) = [module for module in _modules() if module.name == "launch.py"]
    return launcher.read_text(encoding="utf-8")


def test_the_kit_starts_a_process_in_two_calls_the_run_and_the_background_start() -> (
    None
):
    """`launch` starts every process the kit starts, `gitcmd` and `runner` through it;
    no other module starts one. In `launch` there are two calls, the `run` that waits
    and the `Popen` of the start that does not, with no `check_output` or `call` beside
    them."""
    callees = {
        module.name: sorted(_subprocess_callees(module.read_text(encoding="utf-8")))
        for module in _modules()
    }

    assert {name: found for name, found in callees.items() if found} == {
        "launch.py": _LAUNCHER_CALLEES
    }


def _subprocess_reads(source: str) -> list[str]:
    """Everything `source` takes from `subprocess`, one entry for each time, sorted.

    An attribute read of the module (`subprocess.run`, by its name or an alias) is the
    attribute's name. A name taken with `from subprocess import` is that name, and
    `from subprocess import *` is `*`. The module used as a value, which is how
    `getattr(subprocess, "Popen")` or `x = subprocess` reaches the rest, is `<module>`.
    A name the source binds to a member (`Popen = subprocess.Popen`) reads that member
    again every time it is used for something but an annotation: called, subclassed,
    copied or handed on, since each of those reaches the member without `subprocess`
    written beside it.
    """
    tree = ast.parse(source)
    modules: set[str] = set()
    reads: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name == "subprocess"
            )
        elif (
            isinstance(node, ast.ImportFrom)
            and node.level == 0
            and node.module == "subprocess"
        ):
            reads.extend(alias.name for alias in node.names)
    read_through_an_attribute: set[int] = set()
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id in modules
        ):
            reads.append(node.attr)
            read_through_an_attribute.add(id(node.value))
    reads.extend(
        "<module>"
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and node.id in modules
        and id(node) not in read_through_an_attribute
    )
    bound = _names_bound_to_the_module(tree, modules)
    typed = annotation_node_ids(tree)
    reads.extend(
        bound[node.id]
        for node in ast.walk(tree)
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Load)
        and node.id in bound
        and id(node) not in typed
    )
    return sorted(reads)


def test_the_launcher_takes_from_subprocess_its_types_constants_and_two_calls() -> None:
    """The call count sees a start that is spelled as a call through `subprocess`. A
    further start next to the two can be reached without one: `P = subprocess.Popen`,
    `getattr` on the module, a subclass, `functools.partial(subprocess.run, ...)` or
    `from subprocess import *`. Each of those reads from `subprocess` something more
    than the names below, or reads one of them once too often. `Popen` is read twice,
    once to hand the type on and once for the call of the start that does not wait;
    `PIPE`, `DEVNULL` and `STDOUT` are handed on for the callers of that start. The
    names the launcher binds to them are read in its own annotations and nowhere else,
    so a call, a subclass or a copy of `Popen(...)` in `launch` reads one more."""
    reads = _subprocess_reads(_launcher_source())

    assert reads == _LAUNCHER_READS


@pytest.mark.parametrize(
    "extra",
    [
        "\n\ndef extra(argv):\n    return subprocess.run(argv)\n",
        "\n\ndef extra(argv):\n    return subprocess.Popen(argv)\n",
        "\n\ndef extra(argv):\n    return Popen(argv, shell=True)\n",
        "\n\nclass Own(Popen):\n    pass\n\n\ndef extra(argv):\n    return Own(argv)\n",
        "\n\ndef extra(argv):\n    return Popen[bytes](argv, shell=True)\n",
        "\n\ndef extra(runner, argv):\n    return runner(argv, stdout=PIPE)\n",
        "\n\nextra = Popen\n",
        "\n\ndef extra(argv):\n    return getattr(subprocess, 'Popen')(argv)\n",
    ],
    ids=[
        "a-third-call-of-run",
        "a-second-call-of-popen-through-subprocess",
        "a-start-through-the-name-the-launcher-binds-to-popen",
        "a-subclass-of-that-name",
        "a-subscripted-start-through-that-name",
        "a-constant-the-launcher-binds-handed-on",
        "a-copy-of-that-name",
        "getattr-on-the-module",
    ],
)
def test_a_start_added_to_the_launcher_changes_what_the_two_guards_read(
    extra: str,
) -> None:
    source = _launcher_source() + extra

    assert (sorted(_subprocess_callees(source)), _subprocess_reads(source)) != (
        _LAUNCHER_CALLEES,
        _LAUNCHER_READS,
    )


@pytest.mark.parametrize(
    ("source", "reads"),
    [
        ("import subprocess\nsubprocess.run(['a'])\n", ["run"]),
        (
            "import subprocess\nsubprocess.run(['a'])\nsubprocess.run(['b'])\n",
            ["run", "run"],
        ),
        ("import subprocess\nP = subprocess.Popen\nP(['a'])\n", ["Popen", "Popen"]),
        (
            "import subprocess\nPopen = subprocess.Popen\nPopen(['a'], shell=True)\n",
            ["Popen", "Popen"],
        ),
        (
            "import subprocess\nPopen = subprocess.Popen\n"
            "class Own(Popen):\n    pass\n",
            ["Popen", "Popen"],
        ),
        (
            "import subprocess\nPopen = subprocess.Popen\nCopy = Popen\n",
            ["Popen", "Popen"],
        ),
        (
            "import subprocess\nPIPE = subprocess.PIPE\n"
            "def f(run):\n    return run(['a'], stdout=PIPE)\n",
            ["PIPE", "PIPE"],
        ),
        (
            "import subprocess\nPopen = subprocess.Popen\n"
            "def f(child: Popen[bytes], other: Popen) -> Popen[bytes]:\n"
            "    held: Popen[bytes] | None = None\n"
            "    return child\n",
            ["Popen"],
        ),
        ("import subprocess\ngetattr(subprocess, 'Popen')(['a'])\n", ["<module>"]),
        ("import subprocess\nx = subprocess\nx.Popen(['a'])\n", ["<module>"]),
        ("import subprocess\nclass Q(subprocess.Popen):\n    pass\n", ["Popen"]),
        (
            "import functools\nimport subprocess\n"
            "functools.partial(subprocess.run, ['a'])()\n",
            ["run"],
        ),
        ("from subprocess import *\nPopen(['a'])\n", ["*"]),
        ("from subprocess import Popen as P\nP(['a'])\n", ["Popen"]),
        ("import subprocess as sp\nsp.check_output(['a'])\n", ["check_output"]),
        (
            "import subprocess\nT = subprocess.TimeoutExpired\n"
            "C = subprocess.CompletedProcess\n",
            ["CompletedProcess", "TimeoutExpired"],
        ),
    ],
    ids=[
        "a-call",
        "a-call-twice",
        "an-alias-of-popen",
        "a-call-of-the-name-the-module-binds",
        "a-subclass-of-the-name-the-module-binds",
        "a-copy-of-the-name-the-module-binds",
        "a-constant-the-module-binds",
        "an-annotation-reads-nothing",
        "getattr",
        "the-module-as-a-value",
        "a-subclass",
        "a-partial-of-run",
        "a-star-import",
        "a-member-with-an-alias",
        "an-alias-of-the-module",
        "the-two-types",
    ],
)
def test_the_scan_of_what_is_taken_from_subprocess_sees_every_way_of_reaching_it(
    source: str, reads: list[str]
) -> None:
    assert _subprocess_reads(source) == reads


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.system\n",
        "from gd_kit.launch import launch\nlaunch(['a'])\n",
        "x = 'subprocess.run'\n",
        "def subprocess():\n    pass\nsubprocess()\n",
    ],
    ids=["another-module", "the-launcher", "a-string", "a-function-of-that-name"],
)
def test_the_scan_of_what_is_taken_from_subprocess_leaves_the_rest_alone(
    source: str,
) -> None:
    assert _subprocess_reads(source) == []


@pytest.mark.parametrize(
    ("source", "callee"),
    [
        ("import subprocess\nsubprocess.run(['a'])\n", "subprocess.run"),
        ("import subprocess\nsubprocess.Popen(['a'])\n", "subprocess.Popen"),
        (
            "import subprocess\nsubprocess.check_output(['a'])\n",
            "subprocess.check_output",
        ),
        ("import subprocess\nsubprocess.call(['a'])\n", "subprocess.call"),
        ("import subprocess as sp\nsp.run(['a'])\n", "sp.run"),
        ("from subprocess import Popen\nPopen(['a'])\n", "Popen"),
        ("from subprocess import run as go\ngo(['a'])\n", "go"),
        (
            "import subprocess\ndef f():\n    return subprocess.getoutput('a')\n",
            "subprocess.getoutput",
        ),
        (
            "import subprocess\nPopen = subprocess.Popen\nPopen(['a'], shell=True)\n",
            "Popen",
        ),
        (
            "import subprocess\nrun = subprocess.run\n"
            "def f(argv):\n    return run(argv)\n",
            "run",
        ),
    ],
    ids=[
        "run",
        "popen",
        "check-output",
        "call",
        "alias",
        "member-taken-from-the-module",
        "member-with-an-alias",
        "in-a-function",
        "the-name-the-module-binds-to-popen",
        "the-name-the-module-binds-to-run",
    ],
)
def test_the_scan_for_starts_sees_every_call_made_through_subprocess(
    source: str, callee: str
) -> None:
    assert _subprocess_callees(source) == [callee]


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess\nCompleted = subprocess.CompletedProcess\n",
        "import os\nos.system('a')\n",
        "from gd_kit.launch import launch\nlaunch(['a'])\n",
        "x = 'subprocess.run'\nprint(x)\n",
        "import subprocess\nPopen = subprocess.Popen\n"
        "def f() -> Popen[bytes]:\n    pass\n",
        "import subprocess\nrun = subprocess.run\nother = run\n",
    ],
    ids=[
        "no-call",
        "another-module",
        "the-launcher",
        "a-string",
        "a-name-bound-and-used-in-an-annotation",
        "a-name-bound-and-copied",
    ],
)
def test_the_scan_for_starts_leaves_what_is_not_a_call_through_subprocess_alone(
    source: str,
) -> None:
    assert _subprocess_callees(source) == []


def test_the_repository_environment_variable_name_is_defined_once() -> None:
    """`GITHUB_REPOSITORY` is assigned once, in the kit, and imported by every other
    module."""
    root = find_root(Path(__file__).resolve().parent)
    definitions: list[str] = []
    for path in sorted(
        [
            *(root / "packages").rglob("*.py"),
            *(root / ".claude").rglob("scripts/**/*.py"),
        ]
    ):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        definitions.extend(
            f"{path.relative_to(root)}:{node.lineno}"
            for node in ast.walk(tree)
            if isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and node.value.value == "GITHUB_REPOSITORY"
        )

    assert len(definitions) == 1, definitions
    assert definitions[0].startswith("packages/gd-kit/src/gd_kit/runner.py:"), (
        definitions
    )


def test_the_variable_is_importable_from_the_runner_and_names_what_github_sets() -> (
    None
):
    from gd_kit import runner

    assert runner.REPOSITORY_ENV_VAR == "GITHUB_REPOSITORY"


def _private_functions(tree: ast.Module) -> list[ast.FunctionDef]:
    return [
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name.startswith("_")
        and not node.name.startswith("__")
    ]


def _is_used(
    module: str, function: ast.FunctionDef, trees: Mapping[str, ast.Module]
) -> bool:
    """Whether its own module, or an explicit import of it, refers to `function` outside
    itself.

    A reference inside the function's own body is not a use, so a helper that only calls
    itself is dead. A name another module happens to define for itself is not a use
    either, nor is the attribute of an imported module: a use is a name in the module
    that defines the function, or `from <that module> import <the name>`.
    """
    inside = {id(node) for node in ast.walk(function)}
    for node in ast.walk(trees[module]):
        if (
            isinstance(node, ast.Name)
            and node.id == function.name
            and id(node) not in inside
        ):
            return True
    return any(
        isinstance(node, ast.ImportFrom)
        and node.module == module
        and any(alias.name == function.name for alias in node.names)
        for tree in trees.values()
        for node in ast.walk(tree)
    )


def _unused_private_functions(sources: Mapping[str, str]) -> list[str]:
    """The `module:name` of every module-level private function that nothing uses.

    `sources` maps the dotted name of a module to its text. What counts as a use is in
    `_is_used`.
    """
    trees = {module: ast.parse(text) for module, text in sources.items()}
    return sorted(
        f"{module}:{function.name}"
        for module, tree in trees.items()
        for function in _private_functions(tree)
        if not _is_used(module, function, trees)
    )


def _kit_sources() -> dict[str, str]:
    return {
        ".".join(("gd_kit", *module.relative_to(_source()).with_suffix("").parts)): (
            module.read_text(encoding="utf-8")
        )
        for module in _modules()
    }


def test_no_private_function_of_the_kit_is_defined_and_never_used() -> None:
    """Dead code is code nothing calls: a module-level helper that no name in the kit
    refers to."""
    assert _unused_private_functions(_kit_sources()) == []


# The check is only worth having if it can fail, so these cases are the dead code it
# must find.

_MODEL = "gd_kit.profile.model"
_VALIDATE = "gd_kit.profile.validate"
_LISTED = "def _listed(names):\n    return ', '.join(names)\n"
_REPORT = "\n\ndef report(names):\n    return _listed(names)\n"


def test_a_dead_helper_is_found_though_another_module_uses_the_same_name() -> None:
    sources = {_MODEL: _LISTED, _VALIDATE: _LISTED + _REPORT}

    assert _unused_private_functions(sources) == [f"{_MODEL}:_listed"]


def test_a_function_that_only_calls_itself_is_dead() -> None:
    sources = {_MODEL: "def _walk(depth):\n    return _walk(depth - 1)\n"}

    assert _unused_private_functions(sources) == [f"{_MODEL}:_walk"]


def test_a_helper_used_in_its_own_module_is_not_dead() -> None:
    assert _unused_private_functions({_MODEL: _LISTED + _REPORT}) == []


def test_a_helper_another_module_imports_by_name_is_not_dead() -> None:
    sources = {_MODEL: _LISTED, _VALIDATE: f"from {_MODEL} import _listed\n" + _REPORT}

    assert _unused_private_functions(sources) == []


def test_a_helper_reached_only_as_the_attribute_of_another_module_is_dead() -> None:
    other = "def report(model, names):\n    return model._listed(names)\n"

    assert _unused_private_functions({_MODEL: _LISTED, _VALIDATE: other}) == [
        f"{_MODEL}:_listed"
    ]


def test_a_helper_another_module_defines_and_a_third_imports_is_not_a_use() -> None:
    """Only an import from the module that defines the function counts, not one of its
    name."""
    other = "gd_kit.profile.other"
    sources = {
        _MODEL: _LISTED,
        other: _LISTED,
        _VALIDATE: f"from {other} import _listed\n" + _REPORT,
    }

    assert _unused_private_functions(sources) == [f"{_MODEL}:_listed"]
