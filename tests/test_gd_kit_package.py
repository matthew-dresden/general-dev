"""`packages/gd-kit` is a small package another repository can install on its own.

The kit holds the release and repository tooling this repository shares with others, so it must
stand alone: it declares no dependency, imports only the standard library and itself, and carries
what `pip install "gd-kit @ git+https://github.com/<owner>/<repo>@<tag>#subdirectory=packages/gd-kit"`
needs to build it (a build backend, the `src` layout and a README). This repository does not install
it; it reaches the source through `PYTHONPATH`, so these cases are what keep the package installable
without a build step in the suite.
"""

from __future__ import annotations

import ast
import sys
import tomllib
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config.repo import find_root

_EXPECTED_MODULES = (
    "conventional",
    "gitcmd",
    "github_settings",
    "githooks",
    "release",
    "runner",
    "secrets_scan",
    "semver",
)


def _package() -> Path:
    return find_root(Path(__file__).resolve().parent) / "packages" / "gd-kit"


def _source() -> Path:
    return _package() / "src" / "gd_kit"


def _project() -> dict[str, Any]:
    parsed = tomllib.loads((_package() / "pyproject.toml").read_text(encoding="utf-8"))
    return parsed


def _modules() -> list[Path]:
    return sorted(_source().glob("*.py"))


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


def test_the_readme_says_how_to_pin_the_kit_from_another_repository() -> None:
    readme = (_package() / "README.md").read_text(encoding="utf-8")

    assert "pip install" in readme
    assert "git+https://github.com/" in readme
    assert "#subdirectory=packages/gd-kit" in readme
