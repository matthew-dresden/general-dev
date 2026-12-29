"""Contract tests for the repository root's pyproject.toml.

These tests pin the pytest and coverage values pyproject.toml configures:
the pythonpath entry that makes `import devcontainer_config` resolve, and
the coverage fail_under gate of 100 percent, which holds only while every
path of both packages is measured.

The `.gitignore` allowlist assertions this module used to carry for
`pyproject.toml`, `tests/` and `.claude/` (plus the `.claude/
settings.local.json` negative) now live in
`tests/test_gitignore_allowlist.py`, which asserts those same three roots
alongside `provider/` and `remote-instances/` as one allowlist instead of
splitting the same concern across two files. This module no longer runs
`git check-ignore` itself; it shares only the repository-root resolution
with `tests/test_gitignore_allowlist.py`, through `tests/gitignore_check.py`'s
`repo_root()`, so neither module keeps an independent copy of how the
checkout root is found.

The files that declare the development environment are pinned here too. `uv.lock` is
tracked and records exactly what `pyproject.toml` declares. Both are read as files, so
the check needs no network and no interpreter other than the one running the suite;
`uv`'s own `--locked` check, which the Makefile turns on, is the gate that runs against
a real resolution. The Makefile's side of that gate is run for real, with a stand-in for
`uv` that records the environment it was started in, so every recipe that reaches `uv`
is shown to require the lock. `.python-version` is the one place that names the
interpreter the suite runs on, and neither the Makefile nor a workflow names another
(`tests/test_ci_workflow.py` reads the workflow side).
"""

from __future__ import annotations

import os
import re
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from conftest import _makefile_text
from docker_stub import command_timeout
from gitfixtures import tracked_files
from gitignore_check import repo_root
from python_version_support import (
    PYTHON_VERSION_FILE,
    interpreter_selections,
    python_version_text,
    requires_python_floor,
)
from test_makefile_contract import _run_make
from workflow_steps import write_stub

_LOCK_RELATIVE_PATH = "uv.lock"
_TIMEOUT_ENV_VAR = "PROJECT_CONFIG_TEST_TIMEOUT_SECONDS"

# The files that declare the development environment, each of which a fresh clone needs.
_TRACKED_ENVIRONMENT_FILES = (_LOCK_RELATIVE_PATH, PYTHON_VERSION_FILE)


def _load_pyproject() -> dict[str, Any]:
    return tomllib.loads((repo_root() / "pyproject.toml").read_text())


def _load_lock() -> dict[str, Any]:
    path = repo_root() / _LOCK_RELATIVE_PATH
    assert path.is_file(), (
        f"{_LOCK_RELATIVE_PATH} is missing: run `uv lock` and commit it"
    )
    return tomllib.loads(path.read_text(encoding="utf-8"))


def test_coverage_fail_under_is_100() -> None:
    data = _load_pyproject()
    assert data["tool"]["coverage"]["report"]["fail_under"] == 100


def test_coverage_runs_no_omitted_or_excluded_path() -> None:
    """Coverage measures every path of both packages, and rules nothing out.

    The gate is 100 only while nothing under the two `source` entries is
    omitted or excluded: an `omit` entry would name lines the gate never
    counts, and an `exclude_lines`/`exclude_also` entry would name lines the
    report never counts. Coverage's own defaults (a protocol stub body, an
    `@overload`, an `if TYPE_CHECKING:` block) stay out of the measured
    statements without a declaration here, so the file holds no such entry,
    and this test fails the day one is added.
    """
    run = _load_pyproject()["tool"]["coverage"]["run"]
    report = _load_pyproject()["tool"]["coverage"]["report"]
    for key in ("omit", "exclude_lines", "exclude_also"):
        assert key not in run, f"[tool.coverage.run] {key} omits code from the gate"
        assert key not in report, (
            f"[tool.coverage.report] {key} leaves code the gate never counts"
        )


def test_coverage_branch_is_enabled() -> None:
    data = _load_pyproject()
    assert data["tool"]["coverage"]["run"]["branch"] is True


def test_coverage_source_targets_devcontainer_config_and_the_kit() -> None:
    data = _load_pyproject()
    assert data["tool"]["coverage"]["run"]["source"] == [
        ".claude/plugins/devcontainer/scripts/devcontainer_config",
        "packages/gd-kit/src/gd_kit",
    ]


def test_pytest_testpaths_is_tests_dir() -> None:
    data = _load_pyproject()
    assert data["tool"]["pytest"]["ini_options"]["testpaths"] == ["tests"]


def test_pytest_pythonpath_targets_plugin_scripts_and_the_kit_source() -> None:
    data = _load_pyproject()
    assert data["tool"]["pytest"]["ini_options"]["pythonpath"] == [
        ".claude/plugins/devcontainer/scripts",
        "packages/gd-kit/src",
    ]


def test_the_root_project_stays_an_unbuilt_script_project_that_uv_never_installs() -> (
    None
):
    """The kit reaches this repository through PYTHONPATH only, like
    devcontainer_config, so `uv run` and `uv sync` must never try to build the root or
    fetch a build backend."""
    data = _load_pyproject()
    assert data["tool"]["uv"]["package"] is False
    assert "build-system" not in data
    assert "workspace" not in data["tool"]["uv"]
    assert "gd-kit" not in str(data.get("dependency-groups"))
    assert "dependencies" not in data["project"]


def test_requires_python_floor_is_311() -> None:
    data = _load_pyproject()
    assert data["project"]["requires-python"] == ">=3.11"


# ---------------------------------------------------------------------------
# The lock is tracked and records what pyproject.toml declares
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", _TRACKED_ENVIRONMENT_FILES)
def test_the_file_that_declares_the_environment_is_tracked(name: str) -> None:
    tracked = tracked_files(repo_root(), name, timeout=command_timeout())
    assert tracked == [name], (
        f"{name} is not tracked by git, so a fresh clone and CI resolve their own "
        "versions; re-include it in .gitignore and commit it"
    )


def _canonical(name: str) -> str:
    """The name as `uv` writes it in the lock: lower case, runs of `-`, `_` and `.` as
    one `-`."""
    return re.sub(r"[-_.]+", "-", name).lower()


_REQUIREMENT = re.compile(
    r"(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)\s*(?P<specifier>[<>=!~][^;@\[(]*)?"
)


def _specifiers(text: str | None) -> frozenset[str]:
    return frozenset(part for part in (text or "").replace(" ", "").split(",") if part)


def _declared(requirements: Iterable[object]) -> dict[str, frozenset[str]]:
    """Name to version specifiers of requirement strings, refusing a shape this reader
    skips."""
    found: dict[str, frozenset[str]] = {}
    for requirement in requirements:
        match = (
            _REQUIREMENT.fullmatch(requirement.strip())
            if isinstance(requirement, str)
            else None
        )
        assert match is not None, (
            f"requirement {requirement!r} has a form this test does not read (a "
            "marker, an extra, a URL or an included group): teach the reader that form"
        )
        found[_canonical(match.group("name"))] = _specifiers(match.group("specifier"))
    return found


def _recorded(entries: Iterable[object]) -> dict[str, frozenset[str]]:
    """Name to version specifiers of the entries the lock records for one requirement
    list."""
    found: dict[str, frozenset[str]] = {}
    for entry in entries:
        assert isinstance(entry, dict) and set(entry) <= {"name", "specifier"}, (
            f"lock entry {entry!r} has a key this test does not read (a marker, an "
            "extra, a source): teach the reader that key"
        )
        found[_canonical(entry["name"])] = _specifiers(entry.get("specifier"))
    return found


def _differences(
    label: str, declared: dict[str, frozenset[str]], recorded: dict[str, frozenset[str]]
) -> list[str]:
    problems = [
        f"{label}: {name} is declared in pyproject.toml and absent from the lock"
        for name in sorted(declared.keys() - recorded.keys())
    ]
    problems += [
        f"{label}: {name} is in the lock and no longer declared in pyproject.toml"
        for name in sorted(recorded.keys() - declared.keys())
    ]
    problems += [
        f"{label}: {name} is declared with specifier {sorted(declared[name])} and "
        "locked with "
        f"{sorted(recorded[name])}"
        for name in sorted(declared.keys() & recorded.keys())
        if declared[name] != recorded[name]
    ]
    return problems


def _lock_drift(pyproject: dict[str, Any], lock: dict[str, Any]) -> list[str]:
    """Each way `lock` records something other than `pyproject` declares; empty when
    they agree.

    It compares what the lock stores about the root project, which `uv` writes from
    `pyproject.toml` and checks before it installs: the interpreter requirement and
    every dependency specifier, each as a set of clauses so that spacing and order,
    which `uv` rewrites, are not drift, and the project's own name and version, its
    dependencies and every dependency group.
    """
    project = pyproject["project"]
    problems: list[str] = []
    if _specifiers(lock.get("requires-python")) != _specifiers(
        project["requires-python"]
    ):
        problems.append(
            f"requires-python: pyproject.toml says {project['requires-python']!r}, "
            f"the lock says {lock.get('requires-python')!r}"
        )
    roots = [
        entry
        for entry in lock.get("package", [])
        if entry.get("source") == {"virtual": "."}
    ]
    if len(roots) != 1:
        return [
            *problems,
            f"the lock has {len(roots)} entries for the root project, expected 1",
        ]
    root = roots[0]
    if (root.get("name"), root.get("version")) != (
        _canonical(project["name"]),
        project["version"],
    ):
        problems.append(
            f"project: pyproject.toml says {project['name']} {project['version']}, "
            f"the lock says {root.get('name')} {root.get('version')}"
        )
    metadata = root.get("metadata", {})
    groups = pyproject.get("dependency-groups", {})
    recorded = metadata.get("requires-dev", {})
    for group in sorted(groups.keys() | recorded.keys()):
        problems += _differences(
            f"dependency group {group!r}",
            _declared(groups.get(group, [])),
            _recorded(recorded.get(group, [])),
        )
    problems += _differences(
        "dependencies",
        _declared(project.get("dependencies", [])),
        _recorded(metadata.get("requires-dist", [])),
    )
    return problems


def test_the_lock_records_what_pyproject_declares() -> None:
    """`[tool.uv]` settings such as `exclude-newer` are not compared, since `UV_LOCKED`
    is the gate that checks them against a real resolution."""
    drift = _lock_drift(_load_pyproject(), _load_lock())
    assert drift == [], (
        "uv.lock is stale against pyproject.toml; run `uv lock`:\n" + "\n".join(drift)
    )


def _pyproject_of(dev: list[str], *, requires_python: str = ">=3.11") -> dict[str, Any]:
    return {
        "project": {
            "name": "Sample_Project",
            "version": "1.2.3",
            "requires-python": requires_python,
        },
        "dependency-groups": {"dev": dev},
    }


def _lock_of(
    dev: list[dict[str, str]],
    *,
    requires_python: str = ">=3.11",
    source: dict[str, str] | None = None,
) -> dict[str, Any]:
    return {
        "requires-python": requires_python,
        "package": [
            {
                "name": "sample-project",
                "version": "1.2.3",
                "source": source or {"virtual": "."},
                "metadata": {"requires-dev": {"dev": dev}},
            },
            {
                "name": "pytest",
                "version": "9.0.0",
                "source": {"registry": "https://example.test"},
            },
        ],
    }


def test_a_lock_that_records_the_declared_requirements_reports_no_drift() -> None:
    pyproject = _pyproject_of(["pytest>=8, <10", "Types_PyYAML"])
    lock = _lock_of(
        [{"name": "pytest", "specifier": "<10,>=8"}, {"name": "types-pyyaml"}],
    )
    assert _lock_drift(pyproject, lock) == []


@pytest.mark.parametrize(
    ("pyproject_dev", "lock_dev", "named"),
    [
        pytest.param(
            ["pytest", "ruff"], [{"name": "pytest"}], "ruff is declared", id="added"
        ),
        pytest.param(
            ["pytest"],
            [{"name": "pytest"}, {"name": "ruff"}],
            "ruff is in the lock",
            id="removed",
        ),
        pytest.param(
            ["pytest>=9"],
            [{"name": "pytest", "specifier": ">=8"}],
            "pytest is declared with specifier",
            id="specifier-changed",
        ),
    ],
)
def test_a_dependency_changed_in_pyproject_only_is_reported(
    pyproject_dev: list[str], lock_dev: list[dict[str, str]], named: str
) -> None:
    drift = _lock_drift(_pyproject_of(pyproject_dev), _lock_of(lock_dev))
    assert len(drift) == 1 and named in drift[0], drift


@pytest.mark.parametrize(
    ("declared", "recorded"),
    [
        pytest.param(">= 3.11,<4", ">=3.11, <4", id="spaces"),
        pytest.param("<4,>=3.11", ">=3.11,<4", id="order"),
    ],
)
def test_an_interpreter_floor_that_uv_wrote_differently_is_not_drift(
    declared: str, recorded: str
) -> None:
    drift = _lock_drift(
        _pyproject_of(["pytest"], requires_python=declared),
        _lock_of([{"name": "pytest"}], requires_python=recorded),
    )
    assert drift == [], drift


def test_a_changed_interpreter_floor_is_reported() -> None:
    drift = _lock_drift(
        _pyproject_of(["pytest"], requires_python=">=3.12"),
        _lock_of([{"name": "pytest"}]),
    )
    assert len(drift) == 1 and drift[0].startswith("requires-python"), drift


def test_a_lock_without_the_root_project_is_reported() -> None:
    drift = _lock_drift(
        _pyproject_of(["pytest"]),
        _lock_of([{"name": "pytest"}], source={"registry": "x"}),
    )
    assert drift == ["the lock has 0 entries for the root project, expected 1"]


# ---------------------------------------------------------------------------
# Every recipe that reaches uv installs from the lock and refuses a stale one
# ---------------------------------------------------------------------------

# The targets whose recipes run uv: ruff, mypy, bandit and pytest each through one
# Makefile variable, so between them they reach every `uv run` the Makefile makes.
_TARGETS_THAT_RUN_UV = (
    "lint-python",
    "lint-types",
    "lint-security",
    "test",
    "coverage",
)

# Appends the lock setting it was started with, then its arguments, to the file named by
# STUB_LOG.
_UV_STUB = 'echo "UV_LOCKED=${UV_LOCKED-unset} $*" >> "$STUB_LOG"'


@pytest.mark.parametrize("target", _TARGETS_THAT_RUN_UV)
@pytest.mark.parametrize(
    "callers_lock",
    [
        pytest.param(None, id="caller-sets-nothing"),
        pytest.param("0", id="caller-loosens-it"),
    ],
)
def test_every_uv_call_a_recipe_makes_requires_the_lock(
    tmp_path: Path, target: str, callers_lock: str | None
) -> None:
    log = tmp_path / "uv-calls.log"
    log.write_text("", encoding="utf-8")
    stub = write_stub(tmp_path / "stubs", "uv", _UV_STUB)
    # The caller's own setting is replaced by the case's, so the value the stub reads is
    # the Makefile's: it supplies the lock when the caller sets none and wins over a
    # caller who turns it off.
    env = {name: value for name, value in os.environ.items() if name != "UV_LOCKED"}
    if callers_lock is not None:
        env["UV_LOCKED"] = callers_lock
    env["PATH"] = f"{stub.parent}{os.pathsep}{env['PATH']}"
    env["STUB_LOG"] = str(log)

    done = _run_make(target, env=env, timeout_env_var=_TIMEOUT_ENV_VAR)

    calls = log.read_text(encoding="utf-8").splitlines()
    assert calls, f"`make {target}` never ran uv:\n{done.stdout}{done.stderr}"
    unlocked = [call for call in calls if not call.startswith("UV_LOCKED=1 ")]
    assert unlocked == [], (
        f"`make {target}` ran uv without UV_LOCKED=1 (the caller's value: "
        f"{callers_lock!r}), so a stale lock would be re-resolved instead of refused: "
        "export it from the Makefile with `:=`, so that a caller's own value cannot "
        "turn it off"
    )


# The subcommands `uv --help` lists in uv 0.13.12. Its `uv <subcommand> --help` gives
# UV_LOCKED as the environment variable of `--locked` for `run`, `sync`, `add`,
# `remove`, `version`, `export`, `tree`, `check` and `audit`, and for none of the others
# (`lock`, `pip`, `venv`, `tool`, `python`, `build`, `publish`, `init`, `cache`, `self`,
# `format`, `auth`, `workspace`, `help`). The Makefile installs and runs through `run`
# and `sync`, so any other subcommand in it is a command the one export does not tie to
# the lock, or one nobody has reviewed for it.
_UV_SUBCOMMANDS = (
    *(
        "run",
        "sync",
        "lock",
        "add",
        "remove",
        "pip",
        "venv",
        "tool",
        "python",
        "export",
    ),
    *(
        "tree",
        "build",
        "publish",
        "init",
        "version",
        "cache",
        "self",
        "format",
        "check",
    ),
    *("audit", "auth", "workspace", "help"),
)

# The options `uv --help` lists before a subcommand and that take a value, which the
# scan steps over with the value; every other option starting with `-` stands alone
# (`--offline`, `--quiet`, `-n`), and `--option=value` is one word.
_UV_OPTIONS_WITH_A_VALUE = (
    *("--cache-dir", "--color", "--allow-insecure-host", "--directory", "--project"),
    "--config-file",
)
_UV_OPTION = rf"(?:(?:{'|'.join(_UV_OPTIONS_WITH_A_VALUE)})(?:=\S+|\s+\S+)|-\S*)"
_UV_COMMAND = re.compile(
    rf"(?:^|[=;&|(@\s])uv(?:\s+{_UV_OPTION})*\s+(?P<subcommand>{'|'.join(_UV_SUBCOMMANDS)})\b"
)


def _uv_subcommands(makefile: str) -> set[str]:
    """Each uv subcommand the Makefile starts, from its variables and recipes, never
    comments."""
    return {
        match.group("subcommand")
        for line in makefile.splitlines()
        if not line.lstrip().startswith("#")
        for match in _UV_COMMAND.finditer(line)
    }


def test_the_makefile_starts_uv_only_with_subcommands_the_lock_setting_governs() -> (
    None
):
    found = _uv_subcommands(_makefile_text())
    assert found, (
        "the Makefile starts no uv command, so this check would pass for nothing"
    )
    assert found <= {"run", "sync"}, (
        f"the Makefile starts uv {sorted(found - {'run', 'sync'})}, "
        "which is not one of the subcommands the lock setting is shown to govern here: "
        "install from the lock with `uv sync` or `uv run`"
    )


@pytest.mark.parametrize(
    ("line", "found"),
    [
        ("PYTEST ?= uv run --group dev pytest", {"run"}),
        ("\t@uv sync --group dev", {"sync"}),
        ("\t@uv pip install -r requirements.txt", {"pip"}),
        ("\t@uv format --check", {"format"}),
        ("PIPX ?= uv --offline pip install foo", {"pip"}),
        ("\t@uv --quiet run pytest", {"run"}),
        ("\t@uv --directory sub run pytest", {"run"}),
        ("\t@uv --project=. --no-cache --color never sync", {"sync"}),
        ("UVX ?= uvx", set()),
        ("UVX ?= uvx --offline ruff", set()),
        ("# every uv run below installs from the lock", set()),
        ("# PIPX ?= uv --offline pip install foo", set()),
        ('\t@printf "%s" "uv                    brew install uv"', set()),
        ("TEST_PREREQUISITE_TOOLS := uv zsh jq timeout", set()),
    ],
    ids=[
        "run",
        "sync",
        "pip",
        "format",
        "flag-before-pip",
        "flag-before-run",
        "option-with-a-value",
        "attached-and-separate-values",
        "uvx",
        "uvx-with-a-flag",
        "comment",
        "comment-with-a-flag",
        "help-row",
        "tool-list",
    ],
)
def test_the_scan_for_uv_subcommands_reads_commands_and_nothing_else(
    line: str, found: set[str]
) -> None:
    assert _uv_subcommands(line) == found


# ---------------------------------------------------------------------------
# One declared interpreter
# ---------------------------------------------------------------------------


def test_python_version_names_one_interpreter_the_project_supports() -> None:
    lines = python_version_text().splitlines()
    assert len(lines) == 1, (
        f"{PYTHON_VERSION_FILE} must hold exactly one version request, it holds "
        f"{len(lines)} lines"
    )
    match = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?", lines[0].strip())
    assert match is not None, (
        f"{PYTHON_VERSION_FILE} holds {lines[0]!r}, which is not a CPython version "
        "request such as 3.14"
    )
    requested = (int(match.group(1)), int(match.group(2)))
    floor = requires_python_floor()
    assert requested >= floor, (
        f"{PYTHON_VERSION_FILE} requests {requested}, below the {floor} that "
        "requires-python in pyproject.toml allows"
    )


def test_the_makefile_selects_no_interpreter_of_its_own() -> None:
    selected = interpreter_selections(_makefile_text())
    assert selected == [], (
        f"the Makefile gives uv an interpreter, which overrides {PYTHON_VERSION_FILE}: "
        f"{selected}"
    )
