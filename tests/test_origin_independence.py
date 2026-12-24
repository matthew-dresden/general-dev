"""No test decides an expected docker context name from the suite's own checkout.

A docker context is named `<repo-slug>-<instance>`, and `repo.repo_slug(root)` reads the
URL of `remote.origin` of the checkout it is given. A test that gave such a function the
checkout the suite runs from, and compared the answer with a literal prefix, passed in a
clone of the real origin and failed in any clone whose origin has another name. These
tests keep that from coming back. They read the test files as text and parse them, so
they depend on no repository, on no origin and on no working directory.

Two patterns are refused, and no others. A call to a function that derives a name from
the origin (`PREFIX_DERIVING_CALLS`, which a test keeps equal to what the package source
shows) that is given the real checkout: `_repo_root()` (unless the module defines a
`_repo_root` that takes a parameter, a scratch repository builder), `Path(...)` of an
expression that mentions `__file__`, `find_root` of one, the working directory
(`Path.cwd()`, `os.getcwd()`, `Path(".")`) or a name assigned from any of them. A test
takes its root from `tests/repo_origin_support.py` instead. And, in the transport test
modules (`LITERAL_FREE_MODULES`), which build their expected names from that module, a
string that starts with the pinned project name and a dash: the expected name comes from
`repo_origin_support.context_name`.

A call that hands the real checkout to a function that never reads its origin, as
`instances.write_engine_address`, whose `root` is documented as unused, is not refused.

What it cannot see: a real checkout that reaches the call through an alias or a helper
(`from conftest import _repo_root as where`, a function that returns it), a fixture, a
`parametrize` value, a walrus, a `for` or `with` target, `functools.partial`,
`os.environ`, or `monkeypatch.chdir` followed by `main()`. A literal prefix is looked
for in the three transport modules only. Running the suite in a clone whose origin has
another name finds what this does not.

What it refuses that is legal, so that a person who meets a false positive knows why:
`Path.cwd()` after `enter_origin_repo` (the guard does not know a scratch repository was
entered; pass the root that `enter_origin_repo` returned), `root / Path(".")`, a
`Path(__file__)` that names a folder of test data, an unrelated function that shares a
name with a listed one (`state`, `cleanup`, `scaffold`) given `Path(".")`, and a name
assigned from the real checkout in one statement and from a scratch root in a later one
(a name stays refused in its whole function, whatever the order). None of them occurs in
the suite today.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pytest
from devcontainer_config import repo

_TESTS_DIR = Path(__file__).resolve().parent
_PACKAGE_DIR = Path(repo.__file__).resolve().parent
_PACKAGE_NAME = repo.__name__.rsplit(".", 1)[0]

# The functions, as `module.function`, that derive a name from the URL of the origin of
# the root they are given. A test below fails when one is added to, renamed in or
# removed from the package without this list following, so it cannot go stale unseen.
PREFIX_DERIVING_CALLS: tuple[str, ...] = (
    "devcontainer_config.containers.list_containers",
    "devcontainer_config.forwards.instance_from_context_name",
    "devcontainer_config.forwards.open_forward",
    "devcontainer_config.forwards.refresh_forward",
    "devcontainer_config.instance_ops.cleanup",
    "devcontainer_config.instance_ops.engine_remove",
    "devcontainer_config.instance_ops.list_state",
    "devcontainer_config.instance_ops.scaffold",
    "devcontainer_config.instance_ops.scaffold_engine",
    "devcontainer_config.instance_ops.state",
    "devcontainer_config.instances.docker_context",
    "devcontainer_config.instances.docker_context_prefix",
    "devcontainer_config.instances.forwarded_port",
    "devcontainer_config.repo.repo_slug",
    "devcontainer_config.transport.context_name_for",
    "devcontainer_config.transport.ensure_context",
    "devcontainer_config.transport.handshake",
    "devcontainer_config.transport.instance_from_context_name",
)

# The test modules whose expected names all come from `repo_origin_support`.
LITERAL_FREE_MODULES: tuple[str, ...] = (
    "test_transport.py",
    "test_transport_azure.py",
    "test_transport_gcp.py",
)

_DERIVING_NAMES = frozenset(name.rsplit(".", 1)[1] for name in PREFIX_DERIVING_CALLS)

# The calls that return the working directory.
_WORKING_DIRECTORY_CALLS = frozenset({"cwd", "getcwd"})

# The prefix of a context name, as a string that starts one: the pinned project name and
# a dash, not preceded by a character that would make it the end of another word or
# of a path.
_LITERAL_PREFIX = re.compile(rf"(?<![\w/.-]){re.escape(repo.PROJECT_NAME)}-")


@dataclass(frozen=True)
class Finding:
    """One place a test depends on the name of the origin of the real checkout."""

    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


def _callee(call: ast.Call) -> str | None:
    """The last name of what `call` calls: `f` for `f(x)` and `m.f(x)`."""
    if isinstance(call.func, ast.Name):
        return call.func.id
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    return None


def _arguments(call: ast.Call) -> list[ast.expr]:
    """Every argument of `call`, positional and keyword."""
    return [*call.args, *(keyword.value for keyword in call.keywords)]


def _takes_a_parameter(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    return bool(
        function.args.posonlyargs or function.args.args or function.args.kwonlyargs
    )


def _real_checkout_calls(tree: ast.Module) -> frozenset[str]:
    """The names a module calls to get the checkout the suite runs from: `_repo_root`
    of `tests/conftest.py`, unless the module defines a function of that name that
    takes a parameter, as a module that builds a scratch repository under the same name
    does. One that takes nothing, as the `_repo_root` of three other modules, gives the
    real checkout just the same."""
    builders = {
        node.name
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and _takes_a_parameter(node)
    }
    return frozenset({"_repo_root"} - builders)


def _is_current_directory_path(call: ast.Call) -> bool:
    """`Path()`, `Path(".")` and `Path("")`, which name the working directory."""
    if call.keywords or len(call.args) > 1:
        return False
    if not call.args:
        return True
    argument = call.args[0]
    return isinstance(argument, ast.Constant) and argument.value in ("", ".")


def _mentions_file(call: ast.Call) -> bool:
    """Whether an argument of `call` mentions `__file__`, the path of the test file."""
    return any(
        isinstance(inner, ast.Name) and inner.id == "__file__"
        for argument in _arguments(call)
        for inner in ast.walk(argument)
    )


def _is_real_checkout_call(node: ast.AST, calls: frozenset[str]) -> bool:
    """A call of one of `calls`, one that names the working directory (`Path.cwd()`,
    `os.getcwd()`, `Path(".")`), `Path` of an argument that mentions `__file__`, which
    is how a test climbs from its own file to the checkout, or `find_root` of one."""
    if not isinstance(node, ast.Call):
        return False
    name = _callee(node)
    if name in calls or name in _WORKING_DIRECTORY_CALLS:
        return True
    if name == "Path":
        return _is_current_directory_path(node) or _mentions_file(node)
    return name == "find_root" and _mentions_file(node)


def _mentions_real_checkout(
    node: ast.AST, calls: frozenset[str], tainted: frozenset[str]
) -> bool:
    """Whether `node` holds the real checkout: a call that names it, or a name assigned
    from one."""
    return any(
        _is_real_checkout_call(inner, calls)
        or (isinstance(inner, ast.Name) and inner.id in tainted)
        for inner in ast.walk(node)
    )


def _target_names(target: ast.expr) -> Iterable[str]:
    if isinstance(target, ast.Name):
        yield target.id
    elif isinstance(target, ast.Tuple | ast.List):
        for element in target.elts:
            yield from _target_names(element)


def _names_assigned_from_real_checkout(
    statements: Iterable[ast.stmt],
    calls: frozenset[str],
    inherited: frozenset[str],
    *,
    into_defs: bool,
) -> frozenset[str]:
    """`inherited` and every name `statements` assign from the real checkout, repeated
    until no further name joins, so `a = _repo_root()` then `b = a / "x"` taints both.

    A definition's own statements are left to that definition unless `into_defs`, so a
    name a function assigns never reaches another function.
    """
    assignments: list[ast.Assign | ast.AnnAssign] = []
    pending: list[ast.AST] = list(statements)
    while pending:
        node = pending.pop()
        if isinstance(node, ast.Assign | ast.AnnAssign) and node.value is not None:
            assignments.append(node)
        is_definition = isinstance(
            node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
        )
        if into_defs or not is_definition:
            pending.extend(ast.iter_child_nodes(node))
    tainted = set(inherited)
    changed = True
    while changed:
        changed = False
        for assignment in assignments:
            if assignment.value is None:
                continue
            if not _mentions_real_checkout(assignment.value, calls, frozenset(tainted)):
                continue
            targets = (
                assignment.targets
                if isinstance(assignment, ast.Assign)
                else [assignment.target]
            )
            for name in (name for target in targets for name in _target_names(target)):
                if name not in tainted:
                    tainted.add(name)
                    changed = True
    return frozenset(tainted)


class _RealCheckoutCalls(ast.NodeVisitor):
    """Finds each call of a name-deriving function that is given the real checkout."""

    def __init__(
        self, path: str, calls: frozenset[str], module_tainted: frozenset[str]
    ) -> None:
        self._path = path
        self._calls = calls
        self._scopes = [module_tainted]
        self.findings: list[Finding] = []

    def _visit_function(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        tainted = _names_assigned_from_real_checkout(
            node.body, self._calls, self._scopes[-1], into_defs=True
        )
        self._scopes.append(tainted)
        self.generic_visit(node)
        self._scopes.pop()

    visit_FunctionDef = _visit_function
    visit_AsyncFunctionDef = _visit_function

    def visit_Call(self, node: ast.Call) -> None:
        name = _callee(node)
        if name in _DERIVING_NAMES:
            if any(
                _mentions_real_checkout(argument, self._calls, self._scopes[-1])
                for argument in _arguments(node)
            ):
                self.findings.append(
                    Finding(
                        self._path,
                        node.lineno,
                        f"{name}() is given the checkout the suite runs from, whose "
                        "origin names the result; take the root from "
                        "tests/repo_origin_support.py",
                    )
                )
        self.generic_visit(node)


def _docstring_constants(tree: ast.Module) -> set[int]:
    """The `id` of every string node that is a module, class or function docstring."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            first = node.body[0] if node.body else None
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                ids.add(id(first.value))
    return ids


def _literal_prefixes(tree: ast.Module, path: str) -> list[Finding]:
    docstrings = _docstring_constants(tree)
    return [
        Finding(
            path,
            node.lineno,
            f"the string {node.value!r} starts with the pinned project name; write "
            "the expected name with repo_origin_support.context_name",
        )
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
        and _LITERAL_PREFIX.search(node.value)
    ]


def findings_in(source: str, path: str, *, literal_free: bool) -> list[Finding]:
    """Every place `source`, the text of the test file `path`, depends on the origin of
    the real checkout, ordered by line. `literal_free` also refuses a string that
    starts a context name."""
    tree = ast.parse(source, filename=path)
    calls = _real_checkout_calls(tree)
    module_tainted = _names_assigned_from_real_checkout(
        tree.body, calls, frozenset(), into_defs=False
    )
    scanner = _RealCheckoutCalls(path, calls, module_tainted)
    scanner.visit(tree)
    found = scanner.findings
    if literal_free:
        found = [*found, *_literal_prefixes(tree, path)]
    return sorted(found, key=lambda finding: (finding.line, finding.message))


def _scan(path: Path) -> list[Finding]:
    return findings_in(
        path.read_text(encoding="utf-8"),
        f"tests/{path.name}",
        literal_free=path.name in LITERAL_FREE_MODULES,
    )


def _test_files() -> list[Path]:
    return sorted(_TESTS_DIR.glob("*.py"))


def test_no_test_gives_the_real_checkout_to_a_function_that_derives_a_name() -> None:
    findings = [
        finding
        for path in _test_files()
        for finding in _scan(path)
        if "is given the checkout" in finding.message
    ]

    assert not findings, (
        "a test decides an expected docker context name from the origin of the "
        "checkout the suite runs from, so it fails in a clone whose origin has "
        "another name:\n" + "\n".join(str(finding) for finding in findings)
    )


def test_no_transport_test_writes_a_context_name_as_a_literal() -> None:
    findings = [
        finding
        for name in LITERAL_FREE_MODULES
        for finding in _scan(_TESTS_DIR / name)
        if "starts with the pinned project name" in finding.message
    ]

    assert not findings, (
        "a transport test hard codes the prefix of a context name instead of taking "
        "it from tests/repo_origin_support.py:\n"
        + "\n".join(str(finding) for finding in findings)
    )


def test_the_guard_reads_the_test_files_it_is_about() -> None:
    names = {path.name for path in _test_files()}

    assert set(LITERAL_FREE_MODULES) <= names
    assert "repo_origin_support.py" in names
    assert Path(__file__).name in names


def _functions_that_derive_a_name_from_a_root(sources: Mapping[str, str]) -> set[str]:
    """`devcontainer_config.<module>.<function>` of every public module-level function
    of `sources` (module name to source text) that takes a `root` and, by the names of
    the calls it makes, reaches `repo_slug`.

    A function reaches `repo_slug` when it calls it, or calls a function that has the
    name of one that does, found over and over until no function joins. A name that two
    functions share can therefore add a function to the set, never leave a real one
    out.
    """
    trees = {module: ast.parse(text) for module, text in sources.items()}
    calls_of: dict[str, set[str]] = {}
    for tree in trees.values():
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                calls_of.setdefault(node.name, set()).update(
                    name
                    for call in ast.walk(node)
                    if isinstance(call, ast.Call)
                    and (name := _callee(call)) is not None
                )
    reaching = {"repo_slug"}
    changed = True
    while changed:
        changed = False
        for name, called in calls_of.items():
            if name not in reaching and called & reaching:
                reaching.add(name)
                changed = True
    return {
        f"{_PACKAGE_NAME}.{module}.{node.name}"
        for module, tree in trees.items()
        for node in tree.body
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        and node.name in reaching
        and not node.name.startswith("_")
        and "root"
        in {
            argument.arg
            for argument in [
                *node.args.posonlyargs,
                *node.args.args,
                *node.args.kwonlyargs,
            ]
        }
    }


def test_the_guard_names_every_function_that_derives_a_name_from_a_root() -> None:
    sources = {
        path.stem: path.read_text(encoding="utf-8")
        for path in sorted(_PACKAGE_DIR.glob("*.py"))
    }

    derived = _functions_that_derive_a_name_from_a_root(sources)

    named = set(PREFIX_DERIVING_CALLS)
    assert derived == named, (
        "PREFIX_DERIVING_CALLS must list exactly the public functions of "
        f"{_PACKAGE_NAME} that take a root and reach repo_slug. Add: "
        f"{sorted(derived - named)}. Remove: {sorted(named - derived)}."
    )


def test_a_function_that_calls_repo_slug_with_a_root_is_one_that_derives_a_name() -> (
    None
):
    sources = {"one": "def name_of(root):\n    return repo_slug(root)\n"}

    assert _functions_that_derive_a_name_from_a_root(sources) == {
        "devcontainer_config.one.name_of"
    }


def test_a_function_that_calls_one_that_derives_a_name_derives_one_too() -> None:
    sources = {
        "one": "def inner(root):\n    return repo_slug(root)\n",
        "two": "def outer(root):\n    return inner(root)\n",
        "three": "def outermost(root):\n    return outer(root)\n",
    }

    assert _functions_that_derive_a_name_from_a_root(sources) == {
        "devcontainer_config.one.inner",
        "devcontainer_config.two.outer",
        "devcontainer_config.three.outermost",
    }


def test_a_call_made_through_a_module_is_found_by_the_name_it_calls() -> None:
    sources = {"one": "def f(root):\n    return repo.repo_slug(root)\n"}

    assert _functions_that_derive_a_name_from_a_root(sources) == {
        "devcontainer_config.one.f"
    }


@pytest.mark.parametrize(
    "source",
    [
        "def f(path):\n    return repo_slug(path)\n",
        "def _f(root):\n    return repo_slug(root)\n",
        "def f(root):\n    return str(root)\n",
        "class C:\n    def f(self, root):\n        return repo_slug(root)\n",
    ],
    ids=["takes-no-root", "private", "never-reaches-it", "a-method"],
)
def test_other_functions_are_not_ones_that_derive_a_name(source: str) -> None:
    assert _functions_that_derive_a_name_from_a_root({"one": source}) == set()


def _flagged_lines(source: str, *, literal_free: bool = False) -> list[int]:
    return [
        finding.line
        for finding in findings_in(source, "sample.py", literal_free=literal_free)
    ]


@pytest.mark.parametrize(
    "source",
    [
        'transport.context_name_for("sandbox", _repo_root())\n',
        'transport.context_name_for("sandbox", root=_repo_root())\n',
        'transport.handshake(runner, instance="x", root=_repo_root(), port=1)\n',
        "transport.ensure_context(runner, root=_repo_root())\n",
        'transport.instance_from_context_name(_repo_root(), "x")\n',
        "repo.repo_slug(_repo_root())\n",
        'instances.docker_context(_repo_root(), "x")\n',
        "instances.docker_context_prefix(_repo_root())\n",
        'forwards.instance_from_context_name(_repo_root(), "x")\n',
        'name = f"{repo.repo_slug(_repo_root())}-x"\n',
        'repo.repo_slug(Path(str(_repo_root())) / "x")\n',
        "repo.repo_slug(find_root(Path(__file__).resolve().parent))\n",
        "repo.repo_slug(repo.find_root(Path(__file__)))\n",
        'repo.repo_slug(Path("."))\n',
        "repo.repo_slug(Path())\n",
        'repo.repo_slug(Path(""))\n',
        "repo.repo_slug(Path.cwd())\n",
        "repo.repo_slug(os.getcwd())\n",
        "repo.repo_slug(repo.find_root(Path.cwd()))\n",
        'instances.docker_context(find_root(Path.cwd()), "x")\n',
        'forwards.open_forward("i", "c", "", "", Path("."), kind=k)\n',
        "instance_ops.scaffold(_repo_root(), name)\n",
        "containers.list_containers(_repo_root(), context)\n",
    ],
    ids=lambda source: source.strip()[:60],
)
def test_the_real_checkout_given_to_a_deriving_function_is_found(source: str) -> None:
    assert _flagged_lines(source) == [1]


@pytest.mark.parametrize(
    "source",
    [
        'def test_x() -> None:\n    here = Path(".")\n    repo.repo_slug(here)\n',
        "def test_x() -> None:\n    here = Path.cwd()\n    repo.repo_slug(here)\n",
        "def test_x() -> None:\n    here = os.getcwd()\n    repo.repo_slug(here)\n",
    ],
    ids=["a-dot", "cwd", "getcwd"],
)
def test_a_name_assigned_from_the_working_directory_is_followed(source: str) -> None:
    assert len(_flagged_lines(source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        "def test_x() -> None:\n"
        "    root = _repo_root()\n"
        '    transport.context_name_for("x", root)\n',
        "def test_x() -> None:\n"
        "    root = _repo_root()\n"
        '    nested = root / "a"\n'
        '    transport.context_name_for("x", nested)\n',
        "def test_x() -> None:\n"
        "    root: Path = _repo_root()\n"
        '    transport.context_name_for("x", root)\n',
        "def test_x() -> None:\n"
        "    root, other = _repo_root(), None\n"
        '    transport.context_name_for("x", root)\n',
        "_ROOT = find_root(Path(__file__).resolve().parent)\n"
        "def test_x() -> None:\n"
        '    instances.docker_context(_ROOT, "x")\n',
        "def test_x() -> None:\n"
        "    root = _repo_root()\n"
        "    def inner() -> None:\n"
        '        transport.context_name_for("x", root)\n',
    ],
    ids=[
        "name-assigned-in-the-function",
        "path-derived-from-that-name",
        "annotated-assignment",
        "tuple-assignment",
        "module-level-name",
        "name-used-in-a-nested-function",
    ],
)
def test_a_name_assigned_from_the_real_checkout_is_followed(source: str) -> None:
    assert len(_flagged_lines(source)) == 1


@pytest.mark.parametrize(
    "source",
    [
        'transport.context_name_for("sandbox", origin_root)\n',
        'transport.context_name_for("sandbox", root=origin_root)\n',
        'instances.docker_context(find_root(tmp_path), "x")\n',
        'instances.docker_context(Path("docs"), "x")\n',
        'instances.docker_context(Path(str(origin_root)), "x")\n',
        'instances.docker_context(Path("a") / "b", "x")\n',
        'instances.write_engine_address(_repo_root(), "x", record)\n',
        "instances.engine_address(_repo_root(), name)\n",
        "scan(_repo_root())\n",
        'root = _repo_root()\nscan(root / "docs")\n',
        "def test_x() -> None:\n"
        "    root = _repo_root()\n"
        "    def test_y() -> None:\n"
        '        transport.context_name_for("x", root=origin_root)\n',
    ],
    ids=lambda source: source.strip().replace("\n", " ")[:60],
)
def test_a_call_that_reads_no_origin_from_the_real_checkout_is_not_found(
    source: str,
) -> None:
    assert _flagged_lines(source) == []


def test_a_module_that_defines_its_own_repo_root_is_not_given_the_real_one() -> None:
    source = (
        "def _repo_root(tmp_path: Path) -> Path:\n"
        "    return origin_repo(tmp_path)\n"
        "\n"
        "def test_x(tmp_path: Path) -> None:\n"
        "    root = _repo_root(tmp_path)\n"
        '    instances.docker_context(root, "x")\n'
        '    instances.docker_context(_repo_root(tmp_path), "x")\n'
    )

    assert _flagged_lines(source) == []


@pytest.mark.parametrize(
    "body",
    [
        "find_root(Path(__file__).resolve().parent)",
        "Path(__file__).resolve().parents[1]",
        "Path.cwd()",
    ],
    ids=["find-root", "parents", "cwd"],
)
def test_a_repo_root_that_takes_no_parameter_is_the_real_checkout(body: str) -> None:
    source = (
        "def _repo_root() -> Path:\n"
        f"    return {body}\n"
        "\n"
        "def test_x() -> None:\n"
        '    transport.context_name_for("x", _repo_root())\n'
    )

    assert _flagged_lines(source) == [5]


def test_a_repo_root_that_takes_only_keywords_builds_a_scratch_repository() -> None:
    source = (
        "def _repo_root(*, parent: Path) -> Path:\n"
        "    return origin_repo(parent)\n"
        "\n"
        "def test_x(tmp_path: Path) -> None:\n"
        '    transport.context_name_for("x", _repo_root(parent=tmp_path))\n'
    )

    assert _flagged_lines(source) == []


@pytest.mark.parametrize(
    "source",
    [
        'instances.docker_context(Path(__file__).resolve().parents[1], "x")\n',
        'instances.docker_context(Path(__file__).resolve().parent.parent, "x")\n',
        'transport.context_name_for("x", Path(__file__).parents[1])\n',
        'transport.context_name_for("x", root=Path(__file__).parents[1])\n',
        "repo.repo_slug(Path(str(__file__)).resolve().parents[2])\n",
        'repo.repo_slug(Path(__file__).resolve().parents[1] / "x")\n',
        'forwards.open_forward("i", "c", "", "", Path(__file__).parent, kind=k)\n',
        "def test_x() -> None:\n"
        "    root = Path(__file__).resolve().parents[1]\n"
        '    transport.context_name_for("x", root)\n',
        "_ROOT = Path(__file__).resolve().parent.parent\n"
        "def test_x() -> None:\n"
        '    instances.docker_context(_ROOT, "x")\n',
    ],
    ids=[
        "parents",
        "parent-parent",
        "a-positional-argument",
        "a-keyword-argument",
        "a-converted-name",
        "a-path-below-it",
        "the-forward-opener",
        "a-name-assigned-from-it",
        "a-module-level-name",
    ],
)
def test_a_root_made_from_the_path_of_the_test_file_is_found(source: str) -> None:
    assert len(_flagged_lines(source)) == 1


def test_the_path_of_the_test_file_is_not_refused_where_no_name_is_derived() -> None:
    source = (
        "def test_x() -> None:\n"
        '    docs = Path(__file__).resolve().parents[1] / "docs"\n'
        "    scan(docs)\n"
        '    instances.write_engine_address(Path(__file__).parents[1], "x", record)\n'
    )

    assert _flagged_lines(source) == []


def test_a_name_assigned_in_one_function_does_not_reach_another() -> None:
    source = (
        "def test_a() -> None:\n"
        "    root = _repo_root()\n"
        "    scan(root)\n"
        "\n"
        "def test_b(tmp_path) -> None:\n"
        "    root = origin_repo(tmp_path)\n"
        '    transport.context_name_for("x", root)\n'
    )

    assert _flagged_lines(source) == []


def test_a_name_reassigned_from_the_real_checkout_in_a_later_function_is_found() -> (
    None
):
    source = (
        "def test_a(tmp_path) -> None:\n"
        "    root = origin_repo(tmp_path)\n"
        '    transport.context_name_for("x", root)\n'
        "\n"
        "def test_b() -> None:\n"
        "    root = _repo_root()\n"
        '    transport.context_name_for("x", root)\n'
    )

    assert _flagged_lines(source) == [7]


def test_every_finding_names_the_file_the_line_and_the_remedy() -> None:
    findings = findings_in(
        '\n\ntransport.context_name_for("x", _repo_root())\n',
        "tests/test_sample.py",
        literal_free=False,
    )

    assert len(findings) == 1
    assert str(findings[0]).startswith("tests/test_sample.py:3: ")
    assert "context_name_for()" in str(findings[0])
    assert "tests/repo_origin_support.py" in str(findings[0])


def _context(instance: str) -> str:
    return f"{repo.PROJECT_NAME}-{instance}"


@pytest.mark.parametrize(
    "source",
    [
        f'name = "{_context("sandbox")}"\n',
        f"name = '{_context('sandbox')}'\n",
        f'argv = ["docker", "context", "use", "{_context("sandbox")}"]\n',
        f'pytest.raises(Error, match="{repo.PROJECT_NAME}-")\n',
        f'name = f"{repo.PROJECT_NAME}-{{instance}}"\n',
        f'def test_x() -> None:\n    assert name == "{_context("sandbox")}"\n',
    ],
    ids=[
        "double-quoted",
        "single-quoted",
        "inside-a-list",
        "a-pattern",
        "an-f-string",
        "an-assertion",
    ],
)
def test_a_literal_context_name_is_found_in_a_literal_free_module(
    source: str,
) -> None:
    assert len(_flagged_lines(source, literal_free=True)) == 1


@pytest.mark.parametrize(
    "source",
    [
        f'def f() -> None:\n    """The name is {_context("x")}."""\n',
        f'"""A module that mentions {_context("x")} in prose."""\n',
        f'class C:\n    """Names {_context("x")}."""\n',
        f'path = "{repo.PROJECT_NAME}/tls-checksum"\n',
        f'name = "my-{repo.PROJECT_NAME}-x"\n',
        f'url = "https://example.invalid/{repo.PROJECT_NAME}-x"\n',
        'name = context_name("sandbox")\n',
    ],
    ids=[
        "function-docstring",
        "module-docstring",
        "class-docstring",
        "a-path-with-a-slash",
        "the-end-of-another-word",
        "a-path-in-a-url",
        "the-helper",
    ],
)
def test_other_text_is_not_a_literal_context_name(source: str) -> None:
    assert _flagged_lines(source, literal_free=True) == []


def test_a_literal_context_name_is_allowed_where_the_module_is_not_literal_free() -> (
    None
):
    assert _flagged_lines(f'name = "{_context("sandbox")}"\n') == []
