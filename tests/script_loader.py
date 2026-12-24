"""Load a hyphen-named script as a module, once per call.

The scripts `vscode-keybindings-install.py`, `resmon-disks.py`,
`vscode-settings-sync.py` and `fix-line-endings.py` under `.devcontainer`, and the
relay listener the Azure module ships to its VM, are run as programs, so their
names are not importable identifiers and they sit outside every package.
`load_script` reads a `.devcontainer` one by name and `load_module` any one by
path, with `importlib`, which gives a test the functions and constants directly,
and a fresh module on every call, so a script that keeps counters in module
globals starts each test from zero. The script's `__name__` is not `__main__`,
so loading one runs none of its `main`.

Like `tests/gitfixtures.py`, this is a sibling module under `tests/` that pytest's
prepend import mode makes importable by name.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

from devcontainer_config import repo

_SCRIPTS_RELATIVE = Path(".devcontainer")


def script_path(filename: str) -> Path:
    """The path of `.devcontainer/<filename>` in the checkout running the suite."""
    root = repo.find_root(Path(__file__).resolve().parent)
    path = root / _SCRIPTS_RELATIVE / filename
    assert path.is_file(), f"{path} does not exist"
    return path


def load_script(filename: str) -> ModuleType:
    """A fresh module object for `.devcontainer/<filename>`, executed but not run."""
    return load_module(script_path(filename))


def load_module(path: Path) -> ModuleType:
    """A fresh module object for the script at `path`, executed but not run.

    No bytecode is written beside the script, and a cached compile is never trusted:
    a bytecode cache is validated by the source's size and whole-second mtime, so an
    edit that keeps both would run the old code, and the tests must see the file as
    it is on disk.
    """
    module_name = f"devcontainer_script_{path.stem.replace('-', '_')}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec is not None and spec.loader is not None, (
        f"{path} cannot be loaded as a module"
    )
    module = importlib.util.module_from_spec(spec)
    cached = importlib.util.cache_from_source(str(path))
    assert not Path(cached).exists(), (
        f"{cached} is a stale compile of {path}; remove it"
    )
    previous = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module
