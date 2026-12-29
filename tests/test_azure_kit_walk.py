"""The azure compute module's gd_kit walk and its empty-walk guard.

The relay listener the azure compute module provisions boots only when the
`gd_kit` package sits beside it in repository shape, and the module delivers
the kit by walking the tree it is applied from (`fileset` over
`packages/gd-kit/src/gd_kit` above the module directory). U33b's live round
found that walk matching zero files: the committed base path stopped one
level short of the tree root, `fileset` over a missing directory answers an
empty set silently, and the empty delivery shipped a crash-looping listener
behind a green apply. This suite pins the corrected walk and the guard twice
over: as a rendering pin, the committed `locals` block evaluated against
mirrors of both layouts the module is applied in (the repository tree and
terragrunt's cache copy), and as text pins, the declared base path, the
precondition, and the precondition message.

The suite keeps the provider-module discipline (`tests/test_azure_module.py`,
`tests/test_gcp_module.py`): nothing here downloads a provider or touches a
cloud. The `terraform` runs are local parses and zero-provider evaluations of
throwaway fixtures under pytest's tmp path, bounded by the same
configurable-timeout pattern as the other suites; the evaluation copies the
committed `locals` block verbatim, so the pins exercise the module's own
expressions, not a restatement. A missing terraform binary fails with the
install hint rather than passing vacuously.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest
from conftest import _repo_root
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable

# The variable and the default bounding the `terraform` commands this suite runs.
_TIMEOUT_ENV_VAR = "AZURE_KIT_WALK_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

_AZURE = _repo_root() / "provider" / "azure"
_COMPUTE_DIR = _AZURE / "modules" / "compute"
_COMPUTE_MAIN = _COMPUTE_DIR / "main.tf"
_KIT_PACKAGE = _repo_root() / "packages" / "gd-kit" / "src" / "gd_kit"

# The two files beside main.tf that the locals block reads with filebase64;
# the fixture copies them so the extracted block evaluates unchanged.
_LISTENER_NAME = "gd-relay-listener.py"
_UNIT_NAME = "gd-relay.service"

# The one declared base path the walk and the read must go through: four
# levels up from the module directory to the root of the tree the module is
# applied from, in the repository tree and in the terragrunt cache copy alike.
_KIT_SRC_DECLARATION = (
    'relay_kit_src = "${path.module}/../../../../packages/gd-kit/src/gd_kit"'
)

# The output the fixture appends to the extracted locals block: the count the
# rendering pins assert against, never a restated number.
_KIT_COUNT_OUTPUT = (
    '\noutput "kit_count" {\n  value = length(local.relay_kit_files)\n}\n'
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _read_code(path: Path) -> str:
    """`_read`, with full-line `#` comments stripped.

    The doctrine pins scan for code shapes, and the module's own comments
    quote those shapes when they document them. Block comments in terraform
    HCL here are all full-line, so dropping lines whose first non-space
    character is `#` is exact for this file.
    """
    return "\n".join(
        line
        for line in path.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def _terraform() -> str:
    """The terraform binary, or a hard failure with the install hint."""
    if shutil.which("terraform") is None:
        pytest.fail(
            "terraform is not on PATH; the kit walk's rendering contract "
            "cannot be checked without it. Install it: "
            "brew install terraform (macOS) or see hashicorp's install guide."
        )
    return resolve_executable("terraform")


def _timeout() -> float:
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def _committed_locals_block() -> str:
    """The compute module's `locals` block, extracted verbatim."""
    text = _read(_COMPUTE_MAIN)
    match = re.search(r"^locals \{.*?^\}", text, re.DOTALL | re.MULTILINE)
    assert match is not None, (
        "provider/azure/modules/compute/main.tf carries no locals block to evaluate"
    )
    return match.group(0)


def _build_tree_fixture(tree_root: Path) -> Path:
    """Mirror the repository layout under `tree_root`; return the module dir.

    The mirror carries the real kit package at `packages/gd-kit/src/gd_kit`,
    the two files the locals read with filebase64, and the committed locals
    block plus the kit-count output, so the module's own expressions decide
    what the walk resolves to.
    """
    shutil.copytree(_KIT_PACKAGE, tree_root / "packages" / "gd-kit" / "src" / "gd_kit")
    module_dir = tree_root / "provider" / "azure" / "modules" / "compute"
    module_dir.mkdir(parents=True)
    shutil.copy2(_COMPUTE_DIR / _LISTENER_NAME, module_dir / _LISTENER_NAME)
    shutil.copy2(_COMPUTE_DIR / _UNIT_NAME, module_dir / _UNIT_NAME)
    (module_dir / "main.tf").write_text(
        _committed_locals_block() + _KIT_COUNT_OUTPUT, encoding="utf-8"
    )
    return module_dir


def _cache_fixture(tmp_path: Path) -> Path:
    """The same mirror, placed where terragrunt's cache copy sits.

    Terragrunt downloads the module source into
    `.terragrunt-cache/<hash>/<copy>` with the tree's internal paths
    preserved, so the copy root holds `packages/` exactly as the repository
    tree does; the hash and the copy-directory names are the test's own
    throwaway tokens.
    """
    tree_root = tmp_path / ".terragrunt-cache" / uuid.uuid4().hex[:16] / "repo"
    tree_root.mkdir(parents=True)
    return _build_tree_fixture(tree_root)


def _evaluate_kit_count(module_dir: Path) -> int:
    """The kit map's size, evaluated by terraform against the fixture."""
    terraform = _terraform()
    timeout = _timeout()
    init = subprocess.run(
        [terraform, "init", "-input=false", "-no-color"],
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=module_dir,
    )
    assert init.returncode == 0, (
        f"terraform init failed in the fixture:\n{init.stdout}{init.stderr}"
    )
    console = subprocess.run(
        [terraform, "console", "-no-color"],
        input="length(local.relay_kit_files)\n",
        capture_output=True,
        text=True,
        timeout=timeout,
        cwd=module_dir,
    )
    assert console.returncode == 0, (
        f"terraform console failed in the fixture:\n{console.stdout}{console.stderr}"
    )
    answered = console.stdout.strip().splitlines()
    if not answered or not answered[-1].strip().isdigit():
        pytest.fail(
            "terraform console did not answer a kit count from the fixture: "
            f"stdout={console.stdout!r} stderr={console.stderr!r}"
        )
    return int(answered[-1].strip())


def _repository_kit_count() -> int:
    """The real package's `*.py` count, read from the repository tree."""
    return len(list(_KIT_PACKAGE.rglob("*.py")))


# ---------------------------------------------------------------------------
# The rendering pins: the committed walk resolves in both layouts.
# ---------------------------------------------------------------------------


def test_the_kit_walk_resolves_in_the_repository_tree(tmp_path: Path) -> None:
    """The committed walk matches every `*.py` of the package, in the tree layout.

    The fixture mirrors the repository: the kit at `packages/gd-kit/src/gd_kit`
    of a tree root, the module at `provider/azure/modules/compute` below it.
    """
    module_dir = _build_tree_fixture(tmp_path / "repo-tree")
    resolved = _evaluate_kit_count(module_dir)
    assert resolved == _repository_kit_count(), (
        f"the compute module's kit walk matched {resolved} files against a "
        f"repository-tree mirror of the real package's "
        f"{_repository_kit_count()} *.py files: the base path does not reach "
        "the tree the module is applied from, so the VM would ship with no "
        "kit and the relay listener would crash-loop at its bootstrap"
    )


def test_the_kit_walk_resolves_in_the_terragrunt_cache_layout(tmp_path: Path) -> None:
    """The committed walk matches every `*.py` of the package, in the cache layout.

    The fixture is the same mirror under `.terragrunt-cache/<hash>/<copy>/`,
    the layout terragrunt applies the module in: the walk must resolve against
    the copy root, which holds the tree's internal paths unchanged.
    """
    module_dir = _cache_fixture(tmp_path)
    resolved = _evaluate_kit_count(module_dir)
    assert resolved == _repository_kit_count(), (
        f"the compute module's kit walk matched {resolved} files against a "
        f"terragrunt-cache mirror of the real package's "
        f"{_repository_kit_count()} *.py files: a plan against the cache "
        "layout ships a kit-less listener behind a green apply, the exact "
        "silent failure this suite exists to refuse"
    )


# ---------------------------------------------------------------------------
# The text pins: one declared base path, the guard, and the guard's message.
# ---------------------------------------------------------------------------


def test_the_walk_reads_one_declared_base_path() -> None:
    """The walk feeding the archive goes through one named base path, four
    levels up."""
    text = _read_code(_COMPUTE_MAIN)
    assert _KIT_SRC_DECLARATION in text, (
        "the module must declare the kit base path once, four levels up from "
        "the module directory to the tree root the module is applied from"
    )
    assert 'fileset(local.relay_kit_src, "**/*.py")' in text, (
        "the kit walk must read the declared base path, not restate a path of its own"
    )
    assert (
        '"packages/gd-kit/src/gd_kit/${script}" => "${local.relay_kit_src}/${script}"'
        in text
    ), (
        "the delivery's map must value every entry through the declared base "
        "path, not restate a path of its own"
    )
    assert '"${path.module}/../../../packages' not in text, (
        "the three-levels-up base path that matched nothing must not return: "
        "from provider/azure/modules/compute it resolves inside provider/, "
        "where no packages/ tree exists"
    )


def _vm_precondition(text: str) -> str:
    """The VM resource's precondition body, scoped to that resource's block.

    The search runs inside the `azurerm_linux_virtual_machine` block only, so
    a second precondition on any other resource can never stand in for this
    one.
    """
    resource = re.search(
        r'resource "azurerm_linux_virtual_machine" "this" \{(.*?)\n\}',
        text,
        re.DOTALL,
    )
    assert resource is not None, "no azurerm_linux_virtual_machine resource found"
    guard = re.search(r"precondition \{(.*?)\n    \}", resource.group(1), re.DOTALL)
    assert guard is not None, (
        "the VM resource carries no precondition: an empty kit walk would "
        "render a kit-less cloud-init behind a green apply again"
    )
    return guard.group(1)


def test_the_vm_resource_carries_the_empty_walk_guard() -> None:
    """The VM resource fails the plan when the walk matches nothing.

    There is no default kit, no embedded copy, no second source: the guard's
    condition is the only answer to an empty walk, and it is a failure.
    """
    guard = _vm_precondition(_read_code(_COMPUTE_MAIN))
    assert re.search(r"condition\s*=\s*length\(local\.relay_kit_files\) > 0", guard), (
        "the precondition must fail the plan exactly when the kit map is empty"
    )


def test_the_guard_message_names_the_module_the_path_and_the_pattern() -> None:
    """The precondition's message names the module, the walked path, the pattern."""
    message = _vm_precondition(_read_code(_COMPUTE_MAIN))
    for fragment in (
        "module provider/azure/modules/compute",
        "applied at ${path.module}",
        "walked ${local.relay_kit_src}",
        "pattern **/*.py",
        "there is no fallback kit",
    ):
        assert fragment in message, (
            f"the empty-walk guard's message must name it: {fragment!r}"
        )
