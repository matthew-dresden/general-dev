"""Shared answers-payload test builders for `tests/test_answers.py`.

`tests/test_answers.py` exercises `devcontainer_config.answers.FIELDS`
directly. Before this extraction it carried its own copy of
`_valid_local_payload` and `_valid_remote_payload`;
those builders now live here so any future consumer under `tests/` can
share them instead of re-declaring the same payload shape.

`_generated_dir` and `_example_root` are shared fixture-tree builders for
`tests/test_render.py` and `tests/test_verify.py`. Both files need an
identical, byte-for-byte-copied checkout of the two real `.example` files
this repository ships; before this extraction each file carried its own
copy of both functions, which risked silently diverging on the next change
to `repo.PRIVATE_FILES` or `repo.example_for`.

`_makefile_text`, `_make_variable` and `_resolve_make_refs` are shared
Makefile-parsing helpers for `tests/test_makefile_contract.py` and
`tests/test_ci_workflow.py`. Both suites need the same `NAME := value`
variable-resolution logic against the repository root `Makefile` --
`tests/test_makefile_contract.py`'s PREREQUISITES-row and guard-loop
assertions, and `tests/test_ci_workflow.py`'s AC-TEST-006 cross-check that
the CI `Install zsh` step and the Makefile's documented Linux package name
cannot drift apart. Before this extraction each file carried its own copy;
`_make_variable` and `_resolve_make_refs` were byte-identical and
`_makefile_text` was functionally identical, so a future change to the
Makefile's assignment syntax would have had to be fixed in two places, and
the AC-TEST-006 drift check itself could have silently mis-resolved while
`tests/test_makefile_contract.py` stayed green.

`_make_default` reads the other form, the `[export] NAME ?= value` of a variable a
caller may set on the command line or in the environment, for the suites that check
a default the Makefile declares (`tests/test_shard_make.py`).

`_postcreate_text`, `_devcontainer_docs_text`, `_function_body`,
`_provisioning_flow_steps` and
`_provisioning_flow_required_steps_prose` are shared
`.devcontainer/.devcontainer.postcreate.sh` / `docs/devcontainer.md` text
extractors for `tests/test_postcreate_hooks.py`
and `tests/test_docs_environment_files.py`, plus a planned consumer,
`tests/test_devcontainer_docs.py` (owned by E3-F2-S2-T3, not yet landed).
These suites need a function body pulled out of the same postCreate
script and the same provisioning-flow steps and required-step enumeration
pulled out of the same doc section; before this extraction
`tests/test_postcreate_hooks.py` carried its own copy of all five
reader/extractor shapes, one of which (`_function_body`, then named
`_git_hooks_step`'s and `_main_body`'s inline regex) stopped at the first
line beginning with a literal `}` rather than scanning brace depth, so a
function body containing any nested `{ ... }` compound command before its
own closing brace would have been truncated. `_function_body` scans brace
depth instead, so no consumer can silently receive a truncated body again.

`FakeRunner` fakes `devcontainer_config.hostprobe.CommandRunner`, the
runner seam `hostprobe.py` defines and `devcontainer_config.transport`
imports and reuses rather than declaring a second, independent runner
type. Both `tests/test_transport.py` and `tests/test_hostprobe.py` import
this single definition (E6-F2-S1-T1); neither file declares its own copy.

`ROOT_HCL_RELATIVE`, `_repo_root`, `_read_repo_file`,
`_first_skip_guard_finding` and `_assert_no_skip_guard` are shared by
`tests/test_tool_version_floors.py` and `tests/test_state_bucket_name.py`
(E5-F2-S1-T2). Both modules read `remote-instances/root.hcl` off the same
repository root and both carry an AC-TEST-007 self-check proving neither
module hides a failure behind a skip, xfail or guarded import; before this
extraction each file declared byte-identical copies of `_repo_root`, the
`ROOT_HCL_RELATIVE` constant, an `ast`-based skip/xfail/guarded-import
detector and its own "does this file exist" reader, which would have let a
future strengthening of the detector land in one module while the other
kept running the older, weaker check.

`pytest_configure` is the one place the environment of the session is made hermetic. It
runs the whole session with git configured by each fixture repository alone, with no
variable naming a repository to act on, and with no askpass of the session
(`tests/gitfixtures.py` explains what is dropped and why), so a suite run inside a
guarded Claude Code session, whose commit guard reaches `git` through the environment,
or started by a git hook, which exports `GIT_DIR`, behaves as it does on a CI runner
and never acts on the repository that runs it. It is a hook and not an autouse fixture
because test modules ask git for the repository root while they are imported, and a
fixture first runs after collection.

The same hook refuses a `PYTEST_TIMEOUT` that is not a positive number of seconds, the
variable the time limit of every test is read from. `pytest-timeout` reads it too, and
it takes `0`, a negative number and `nan` to mean no limit and stops with a traceback
on a word, so the hook runs first and stops the session with a usage error that names
the variable and its value.

The session runs one slice of the suite when `TEST_SHARD_INDEX` and `TEST_SHARD_COUNT`
are set, and every test when neither is. `pytest_configure` refuses a bad pair the same
way, naming the variable, and `pytest_collection_modifyitems` keeps the tests
`gd_kit.shards` assigns to the slice, deselecting the rest the way `-k` does. The
choice is made from the test id, never the position, so every `pytest-xdist` worker,
which collects the suite on its own, keeps the same tests. Once the slice is chosen the
two variables are removed from the process, so the sessions that tests start run the
whole of what they are given.
"""

from __future__ import annotations

import ast
import math
import os
import re
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config import repo
from devcontainer_config.hostprobe import HostProbeError, read_positive_seconds
from gd_kit.shards import COUNT_VARIABLE, INDEX_VARIABLE, ShardError, read_shard
from gitfixtures import hermetic_git_env
from markdown_blocks import Record, collapse, records

ROOT_HCL_RELATIVE = "remote-instances/root.hcl"

# The variable `pytest-timeout` reads the limit of one test from, and the Makefile
# exports. A `pytest` run that does not set it has no limit, which is the answer the
# shared reader gives for an unset variable; the answer is not used.
_TIME_LIMIT_ENV_VAR = "PYTEST_TIMEOUT"
_NO_TIME_LIMIT_SECONDS = math.inf


def _refuse_a_bad_time_limit() -> None:
    """Stop the session with a usage error when `PYTEST_TIMEOUT` is set to anything but
    a positive number of seconds.

    No value means no limit. A person who wants none sets a very large number, so that
    a typo cannot turn the limit off without a word.
    """
    try:
        read_positive_seconds(_TIME_LIMIT_ENV_VAR, _NO_TIME_LIMIT_SECONDS)
    except HostProbeError as error:
        raise pytest.UsageError(
            f"{error}; {_TIME_LIMIT_ENV_VAR} takes a positive number of seconds, as "
            "large as you need"
        ) from error


def _refuse_a_bad_shard() -> None:
    """Stop the session with a usage error naming the variable when the shard variables
    are set to anything but a whole slice number of a whole slice count, or one is set
    without the other."""
    try:
        read_shard(os.environ)
    except ShardError as error:
        raise pytest.UsageError(str(error)) from error


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    """Keep the tests of the slice the shard variables name, and report the rest as
    deselected; with neither variable set every test stays."""
    shard = read_shard(os.environ)
    if shard is None:
        return
    kept = [item for item in items if shard.holds(item.nodeid)]
    left_out = [item for item in items if not shard.holds(item.nodeid)]
    config.hook.pytest_deselected(items=left_out)
    items[:] = kept
    # The variables name the slice of this session. They are removed once it is chosen,
    # so a test that starts a session of its own, or a command that runs one, sees the
    # whole suite and not a slice of it. The process the tests run in is this one, so
    # only the process that collects is changed.
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    patch.delenv(INDEX_VARIABLE)
    patch.delenv(COUNT_VARIABLE)


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config: pytest.Config) -> None:
    """Refuse a bad `PYTEST_TIMEOUT` or shard before the plugin that reads it does, then
    run the whole session, collection included, with git configured and found by each
    fixture repository alone; the process environment is restored when the session
    ends."""
    _refuse_a_bad_time_limit()
    _refuse_a_bad_shard()
    hermetic = hermetic_git_env(os.environ)
    patch = pytest.MonkeyPatch()
    config.add_cleanup(patch.undo)
    for name in sorted(set(os.environ) - set(hermetic)):
        patch.delenv(name)
    for name, value in hermetic.items():
        if os.environ.get(name) != value:
            patch.setenv(name, value)


def _repo_root() -> Path:
    """The git repository root containing this file, resolved via
    `devcontainer_config.repo`."""
    return repo.find_root(Path(__file__).resolve().parent)


def _read_repo_file(relative_path: str, *, error_cls: type[Exception]) -> str:
    """`relative_path` under the repository root, or `error_cls` naming the missing
    file.

    Shared by `tests/test_state_bucket_name.py` (reading
    `remote-instances/root.hcl` as `BucketNameError`) and
    `tests/test_tool_version_floors.py` (reading `remote-instances/root.hcl`
    and `.devcontainer/bundles/terraform.json` as `FloorAssertionError`): both
    need the identical "does not exist under this checkout" failure shape
    but a module-specific exception type, so `error_cls` is a required
    keyword argument rather than each caller re-declaring its own reader.
    """
    full_path = _repo_root() / relative_path
    if not full_path.is_file():
        raise error_cls(f"{relative_path} does not exist under {full_path.parent}")
    return full_path.read_text(encoding="utf-8")


def _first_skip_guard_finding(source: str) -> str | None:
    """A description of the first skip/xfail decorator, `importorskip` call or
    `except ImportError` guard found in `source`, or `None` if there is none.

    Parsed via `ast` rather than grepped, so this cannot be tripped by the
    forbidden names appearing as plain text inside this very function (a
    substring search over the raw module text would match the string
    literals this docstring and this function's own logic necessarily
    contain) -- only a real decorator, a real call, or a real `except`
    handler counts.
    """
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            for decorator in node.decorator_list:
                dotted = ast.unparse(decorator)
                if "pytest.mark.skip" in dotted or "pytest.mark.xfail" in dotted:
                    return f"@{dotted} decorating {node.name}"
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if node.func.attr == "importorskip":
                return "pytest.importorskip(...) call"
        if isinstance(node, ast.Try):
            for handler in node.handlers:
                if handler.type is not None and "ImportError" in ast.unparse(
                    handler.type
                ):
                    return "except ImportError guard"
    return None


def _assert_no_skip_guard(module_path: Path) -> None:
    """Fails naming the first skip/xfail/guarded-import construct found in
    `module_path`.

    `module_path` is always the caller's own `Path(__file__)`, never this
    file's: the property under test (AC-TEST-007) is "this module hides no
    failure behind a skip", which only means something read against the
    module actually declaring the test, not against `tests/conftest.py`
    itself. Both `tests/test_tool_version_floors.py` and
    `tests/test_state_bucket_name.py` route their own
    `test_no_skip_xfail_or_conditional_import_guards_this_module` through
    this single assertion.
    """
    source = module_path.read_text(encoding="utf-8")
    finding = _first_skip_guard_finding(source)
    assert finding is None, (
        f"{finding} found in {module_path.name}; a failure here must never be hidden "
        "behind a skip, xfail or guarded import"
    )


def _synthetic_account_id() -> str:
    """A twelve-digit account-id-shaped value, generated at runtime.

    A twelve-digit run is, by construction, indistinguishable from a real AWS
    account id -- the repo's own secrets scanner
    (`devcontainer_config.secrets._ACCOUNT_ID_PATTERN`) keys on that identical
    shape. Rather than hardcoding a literal that looks like a real identifier,
    this generates a fresh one at runtime, the same way
    `tests/test_secrets.py._sample_account_id` already does for the same
    detector, so no AWS-shaped digit run ever appears in this file's source
    text.
    """
    return str(uuid.uuid4().int)[:12]


def _synthetic_instance_id(hex_length: int) -> str:
    """An `i-`-prefixed instance-id-shaped value with `hex_length` hex chars.

    `devcontainer_config.answers`'s `remote_instance_id` field accepts `i-`
    followed by exactly 8 or 17 lowercase hex characters, which is the exact
    shape `devcontainer_config.secrets._EC2_INSTANCE_ID_PATTERN` keys on.
    Generated at runtime for the same reason `_synthetic_account_id` is: no
    EC2-instance-id-shaped literal appears in source.
    """
    return "i-" + uuid.uuid4().hex[:hex_length]


class FakeRunner:
    """Records every command issued to it and answers from a fixed fixture map.

    `responses` maps an exact command tuple to the `CommandResult` a real
    invocation would have produced; `calls` accumulates `(command, timeout)`
    pairs in issue order, so a test can assert the sequence a probe
    function issued without any of those commands ever reaching a real
    subprocess. A command not present in the fixture map is a
    test-authoring bug, not a way around hermeticity, so this raises
    `AssertionError` naming the unexpected command rather than falling back
    to a default result.
    """

    def __init__(self, responses: dict[tuple[str, ...], object]) -> None:
        self._responses = responses
        self.calls: list[tuple[tuple[str, ...], float | None]] = []

    def __call__(self, command: Sequence[str], timeout_seconds: float | None) -> object:
        key = tuple(command)
        self.calls.append((key, timeout_seconds))
        if key not in self._responses:
            raise AssertionError(f"FakeRunner received an unrecorded command: {key!r}")
        return self._responses[key]


def _valid_local_payload(*, host_proxy: bool = False) -> dict[str, Any]:
    """A complete, valid local-backend answer set.

    The seven always-required answers (`devcontainer_config.answers.FIELDS`
    entries with `Requiredness.ALWAYS`), one of which -- `host_proxy` -- is
    itself an always-required boolean toggle that additionally gates the
    branch-conditional `host_proxy_url` (WHEN_PROXY) entry, mirroring the
    branching rule under test (AC-FUNC-002).
    """
    payload: dict[str, Any] = {
        "backend": "local",
        "developer_name": "Ada Lovelace",
        "git_provider_url": "github.com",
        "default_git_branch": "main",
        "template_name": "python-service",
        "local_docker_context": "desktop-linux",
        "host_proxy": host_proxy,
    }
    if host_proxy:
        payload["host_proxy_url"] = "http://proxy.example.com:8080"
    return payload


def _valid_remote_payload() -> dict[str, Any]:
    """A complete, valid remote-backend answer set, including remote fields."""
    payload = _valid_local_payload()
    payload["backend"] = "remote"
    payload["remote_instance_id"] = _synthetic_instance_id(17)
    payload["remote_aws_region"] = "us-east-1"
    payload["remote_aws_profile"] = "default"
    return payload


def _generated_dir(parent: Path, prefix: str) -> Path:
    """A `parent` subdirectory whose name is generated, never hard-coded."""
    generated = parent / f"{prefix}-{uuid.uuid4().hex}"
    generated.mkdir(parents=True)
    return generated


def _example_root(tmp_path: Path) -> Path:
    """A tmp_path checkout root holding copies of the two real `.example` files.

    Copied byte-for-byte from the real checkout (resolved via
    `repo.find_root`) rather than reconstructed as literal strings, so every
    assertion in this file runs against the examples this repository
    actually ships (AC-TEST-001).
    """
    root = _generated_dir(tmp_path, "checkout")
    real_root = repo.find_root(Path(__file__).resolve().parent)
    for relative in repo.PRIVATE_FILES:
        example_relative = repo.example_for(relative)
        source = real_root / example_relative
        destination = root / example_relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(source.read_bytes())
    return root


def _removed_identifiers() -> tuple[str, ...]:
    """The identifiers deleted at cutover, read from the one file that lists them.

    Read rather than spelled so a test can assert their absence without itself
    containing them. A test that names a removed identifier is an occurrence of
    it, which is exactly what forced `tests/test_ssh_removal.py`'s
    repository-wide scan to carry per-file carve-outs; reading the list removes
    the need for them, and keeps every such assertion in step with the scan
    rather than drifting from it.
    """
    path = Path(__file__).resolve().parent / "data" / "removed-ssh-tokens.txt"
    tokens = tuple(
        t.strip() for t in path.read_text(encoding="utf-8").splitlines() if t.strip()
    )
    assert tokens, (
        f"{path} lists no identifiers; assertions reading it would check nothing"
    )
    return tokens


def _makefile_text() -> str:
    """The repository root `Makefile`, read fresh for every call.

    Not cached at module scope: caching would let one test's assertion
    about the file's content leak into another's failure message instead of
    each test reading the file it is actually asserting about.
    """
    root = repo.find_root(Path(__file__).resolve().parent)
    return (root / "Makefile").read_text(encoding="utf-8")


def _make_variable(makefile_text: str, name: str) -> str:
    """The literal value assigned by a `name := value` line in the Makefile.

    Only supports the simple immediate-assignment form the Makefile uses for
    `TEST_PREREQUISITE_TOOLS` and each `TEST_INSTALL_HINT_<tool>` -- the only
    form `_resolve_make_refs` needs to look up.
    """
    match = re.search(
        r"^" + re.escape(name) + r"\s*:=\s*(.+)$", makefile_text, re.MULTILINE
    )
    assert match is not None, f"no {name!r} variable assignment found in Makefile"
    return match.group(1).strip()


def _make_default(makefile_text: str, name: str) -> str:
    """The default a `[export] name ?= value` line in the Makefile gives `name`.

    The form for a variable that a person or a runner may set on the command line or in
    the environment, and that has a default when they do not.
    """
    match = re.search(
        r"^(?:export )?" + re.escape(name) + r"\s*\?=\s*(\S+)\s*$",
        makefile_text,
        re.MULTILINE,
    )
    assert match is not None, f"no {name!r} default (`?=`) found in Makefile"
    return match.group(1)


def _resolve_make_refs(makefile_text: str, text: str) -> str:
    """`text` with every `$(NAME)` token replaced by `NAME`'s Makefile value.

    The Makefile's PREREQUISITES row and its `test:` recipe guard, and CI's
    `Install zsh` step documentation cross-check, all render their
    install-command wording from shared `TEST_INSTALL_HINT_<tool>` Make
    variables (single-sourced in the Makefile, not typed out twice), so text
    captured out of the Makefile's source carries the literal `$(...)` token
    rather than the value. This is a one-level, test-only substitution
    against that source -- not a general Make evaluator -- so a caller still
    asserts on real install-command text, and a reference that came to name
    a different variable would still be caught.
    """

    def _replace(match: re.Match[str]) -> str:
        return _make_variable(makefile_text, match.group(1))

    return re.sub(r"\$\(([A-Za-z0-9_]+)\)", _replace, text)


def _postcreate_text() -> str:
    """`.devcontainer/.devcontainer.postcreate.sh`, read fresh for every call.

    Consumers: `tests/test_postcreate_hooks.py` (every assertion that reads
    the script's text directly, plus `_git_hooks_step`, `_main_body` and
    `_configure_shell_env_body` via `_function_body`'s default source) and
    `tests/test_devcontainer_docs.py` (the provisioning-flow wiring
    assertions that read the script's text directly). Not
    cached at module scope, for the same reason `_makefile_text` above is
    not: a cached value would let one test's assertion about the file leak
    into another test's failure message instead of each test reading the
    file it is actually asserting about.
    """
    root = repo.find_root(Path(__file__).resolve().parent)
    return (root / ".devcontainer" / ".devcontainer.postcreate.sh").read_text(
        encoding="utf-8"
    )


def _devcontainer_docs_text() -> str:
    """`docs/devcontainer.md`, read fresh for every call.

    Consumers: `_provisioning_flow_steps` and
    `_provisioning_flow_required_steps_prose` below, which
    `tests/test_postcreate_hooks.py`'s provisioning-flow regression tests
    read through, rather than opening its own copy of the file, plus a
    planned consumer, `tests/test_devcontainer_docs.py` (owned by
    E3-F2-S2-T3, not yet landed).
    """
    root = repo.find_root(Path(__file__).resolve().parent)
    return (root / "docs" / "devcontainer.md").read_text(encoding="utf-8")


def _function_body(name: str, text: str | None = None) -> str:
    """The body of shell function `name() { ... }`, scanned by brace depth.

    Consumers: `tests/test_postcreate_hooks.py`'s `_git_hooks_step`,
    `_main_body` and `_configure_shell_env_body`, and
    `tests/test_devcontainer_docs.py`'s `configure_shell_env` and
    `render_hostcreds_shell_block` assertions -- all read a function body out of
    `.devcontainer/.devcontainer.postcreate.sh` (the default source, read
    fresh via `_postcreate_text`). Scans brace depth from the opening `{`
    of `name() {` to the `}` that returns depth to zero, so a body
    containing any nested `{ ... }` compound command is captured in full.
    The extraction this replaces,
    `r"^name\\(\\)\\s*\\{(.*?)^\\}"` matched with `re.MULTILINE |
    re.DOTALL`, stopped at the first line beginning with a literal `}`,
    which is only ever the function's own closing brace when no nested
    compound command's closing brace happens to sit at column 0. Raises an
    `AssertionError` naming `name` when no such function is defined in the
    scanned text, and again if the braces never balance.

    `text` overrides the source scanned, so a caller (this module's own
    nested-brace correctness test in `tests/test_postcreate_hooks.py`) can
    point the scanner at a synthetic fragment instead of the real script.
    """
    source = _postcreate_text() if text is None else text
    header_match = re.search(rf"^{re.escape(name)}\(\)\s*\{{", source, re.MULTILINE)
    assert header_match is not None, (
        f"no {name}() function found in the scanned script text"
    )
    depth = 1
    index = header_match.end()
    while depth > 0:
        assert index < len(source), (
            f"unbalanced braces scanning the {name}() function body"
        )
        character = source[index]
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
        index += 1
    return source[header_match.end() : index - 1]


_PROVISIONING_FLOW_STEPS_ANCHOR = "missing the guarantee:\n\n"


def _provisioning_flow_steps() -> list[Record]:
    """The steps of the provisioning-flow list inside `docs/devcontainer.md`.

    Each step is a `Record`: `first` is the step, `second` is what it depends
    on (a step and its dependency are one list item, `step: depends on`).
    Consumers: `tests/test_postcreate_hooks.py`'s step-order regression
    test and `tests/test_devcontainer_docs.py`'s provisioning-flow row
    assertions. The list follows the paragraph that ends "missing the
    guarantee:" and runs to its first blank line, so a `make hooks-install`
    mention in the section's surrounding prose -- the introductory paragraph
    and the `## Git hooks` section both describe the same command -- cannot
    satisfy an assertion meant for the step list itself.
    """
    doc_text = _devcontainer_docs_text()
    assert _PROVISIONING_FLOW_STEPS_ANCHOR in doc_text, (
        "no provisioning-flow step list found in docs/devcontainer.md: the paragraph "
        f"ending {_PROVISIONING_FLOW_STEPS_ANCHOR.strip()!r} is gone"
    )
    after = doc_text.split(_PROVISIONING_FLOW_STEPS_ANCHOR, 1)[1]
    lines: list[str] = []
    for line in after.splitlines():
        if not line.strip():
            break
        lines.append(line)
    steps = records("\n".join(lines), indent=3)
    assert steps, "the provisioning-flow step list in docs/devcontainer.md has no steps"
    return steps


def _provisioning_flow_required_steps_prose() -> str:
    """The sentence enumerating which provisioning steps abort the build.

    Consumers: `tests/test_postcreate_hooks.py`'s required-step-count
    regression test, plus a planned consumer,
    `tests/test_devcontainer_docs.py`'s exit_with_error-enumeration
    assertion (owned by E3-F2-S2-T3, not yet landed). Bounded from "below
    marks `required`:" to "Each of those aborts the build", so a
    `required` mention anywhere else in the file (the table rows
    themselves, or unrelated prose) cannot satisfy an assertion meant for
    this one enumeration. Line wraps are collapsed to single spaces via
    `markdown_blocks.collapse` so the semicolon-delimited items can be split
    without an embedded newline breaking one in two.
    """
    doc_text = _devcontainer_docs_text()
    match = re.search(
        r"below marks `required`:(.*?)\. Each of those aborts the build",
        doc_text,
        re.DOTALL,
    )
    assert match is not None, "no provisioning-flow exception-step enumeration found"
    return collapse(match.group(1))
