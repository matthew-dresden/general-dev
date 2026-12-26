"""Contract tests for the `make test` target and its wiring into `make validate`.

Three regressions here are silent failures if left unasserted: `test` falling
out of `.PHONY`, which turns it into a no-op the moment a path named exactly
`test` (a file or a directory) exists in the repository root; `validate`
losing `lint`, `test`, or both, which narrows what `make validate` verifies
without any caller noticing; and the `test` recipe reaching for something off
this machine (docker, aws, ssh, curl, an HTTP endpoint), which turns
tests that need nothing outside this machine into environment-dependent ones (AC-10.14).

The suite has one network use, and it is stated once here and above `test:` in the
Makefile: the lint policy tests in `tests/test_lint_rules_intact.py` run the real
linters through `uvx` and `uv`, which download themselves on the first run with a
cold cache. Every later run and every other test stays offline, and the recipe
itself still reaches for nothing off this machine.

E3-F2-S2-T5 adds a second group of assertions: `zsh` became a real host
prerequisite of `make test` once E3-F2-S2-T1's shell-startup tests started
executing a real zsh interpreter, but the `help` recipe's PREREQUISITES block
still promised `uv` alone. `test_prerequisites_test_row_names_the_tool` and
`test_test_recipe_guards_every_prerequisite_tool_before_pytest` pin the
documentation row and the fail-fast guard together so neither can drift from
the other; `test_test_recipe_guard_fails_fast_when_a_tool_is_absent` proves
the guard by actually removing a tool from `PATH` and running `make test`.
The Makefile itself single-sources each tool's install command as a
`TEST_INSTALL_HINT_<tool>` variable, read by both the PREREQUISITES row and
the `test:` recipe's guard; `_resolve_make_refs` resolves a `$(NAME)` token
captured out of the Makefile text back to that variable's own `NAME := value`
line, so this suite still asserts on the real install-command text rather
than the literal token, and a row/guard that came to disagree on a tool's
install command would still be caught. A fourth guard -- cross-checking the
PREREQUISITES row's Linux install command against the package
`.github/workflows/ci.yml` installs -- is out of scope here: E3-F2-S2-T1 owns
that CI step and, per AC-TEST-003 of this unit's own spec, that criterion is
MOVED TO E3-F2-S2-T1 AC-TEST-006, which runs after this unit and can read
both halves of the cross-check.

The Makefile is read through `devcontainer_config.repo.find_root`, resolved
from this test file's own location, so the assertions hold from any working
directory a test runner is invoked from rather than assuming the repository
root is the current directory.

`_makefile_text` and `_resolve_make_refs` are imported from
`tests/conftest.py` rather than defined here (`_make_variable`, the helper
`_resolve_make_refs` calls internally, lives in `tests/conftest.py` too but
is not imported directly by any test in this file): `tests/test_ci_workflow.py`
needs the identical Makefile-variable-resolution logic for AC-TEST-006 (the
cross-check that the CI `Install zsh` step and this file's PREREQUISITES row
name the same package), and a private copy in each file risked one drifting
from the other while its sibling suite stayed green.
"""

from __future__ import annotations

import functools
import os
import re
import shutil
import subprocess
import tomllib
from collections.abc import Sequence
from pathlib import Path

import pytest
from conftest import (
    _make_variable,
    _makefile_text,
    _removed_identifiers,
    _resolve_make_refs,
)
from devcontainer_config import helpline, instances
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files
from markdown_blocks import collapse
from test_ci_workflow import _PACKAGE_COVERAGE_PATHS

# Spec Section 4.1.2 requires the `make test` row to stay "no docker, no AWS,
# no network"; this task's Approach step 2 derives the concrete tokens that
# would signal a breach of that "no network" clause: a container engine, a
# cloud CLI, a remote shell, or an HTTP call reaching off this machine.
OFF_MACHINE_TOKENS: tuple[str, ...] = ("docker", "aws", "ssh", "curl", "http")

# E3-F2-S2-T5 AC-DOC-001 / AC-TEST-001: the host prerequisites of `make test`,
# per the `test` PREREQUISITES row. Defined once so the two parametrized
# suites that exercise each tool (row membership, guard fail-fast behavior)
# cannot list a different tool set from one another.
TEST_PREREQUISITE_TOOLS: tuple[str, ...] = ("uv", "zsh", "jq", "timeout")

# The names a prerequisite tool is found under, when it has more than one: coreutils
# installs the command that ends a process at a time limit as `timeout`, and as
# `gtimeout` where the name `timeout` is taken, which is what Homebrew does on macOS.
_NAMES_OF_A_TOOL: dict[str, tuple[str, ...]] = {"timeout": ("timeout", "gtimeout")}

# The `test:` recipe's opening banner line (`@printf ... running pytest
# suite`) has no shell operators, so this host's `make` runs it by directly
# exec-ing `printf` rather than handing it to `$(SHELL)` first (an
# optimization some `make` implementations apply to operator-free recipe
# lines). `_minimal_path_missing_tool` must therefore keep `printf` resolvable
# in its doctored `PATH` even though `printf` is never one of the tools under
# test, or every doctored run fails before the guard loop it exists to
# exercise ever runs.
_UNGUARDED_RECIPE_UTILITIES: tuple[str, ...] = ("printf",)


def test_the_hermetic_claim_names_its_one_exception() -> None:
    """The policy tests start the real linters, which download themselves on a cold
    cache.

    So `make test` is not network-free on its first run, and each place that says it is
    (the comment above the target, the help row, this module and the quality skill) says
    so once, with the same exception.
    """
    makefile = _makefile_text()
    comment = makefile[: makefile.index("\ntest:\n")].rsplit("\n\n", 1)[-1]
    flat = collapse(re.sub(r"^#", "", comment, flags=re.MULTILINE))
    for needle in ("first run", "download", "tests/test_lint_rules_intact.py"):
        assert needle in flat, f"the comment above `test:` does not say {needle!r}"
    row = re.search(r'row "make test"\s+"host"\s+"([^"]*)"', makefile)
    assert row is not None and "first run" in row.group(1), (
        "the help row says no network"
    )
    assert "first run" in (__doc__ or ""), "this module describes AC-10.14 without it"
    skill = (
        find_root(Path(__file__).resolve().parent)
        / ".agents/skills/gd-quality/SKILL.md"
    )
    entry = collapse(skill.read_text(encoding="utf-8"))
    assert "first run" in entry[entry.index("- `test`") :][:800]


# Where else the claim lives: the two documents that describe how this repository
# reaches gd-kit, the comment in pyproject.toml that explains `package = false`, and the
# comment in the integration workflow that says what separates it from the unit suite.
_FILES_THAT_DESCRIBE_THE_SUITE = (
    "docs/gd-kit.md",
    "docs/adr/0001-shared-gd-kit.md",
    "pyproject.toml",
    ".github/workflows/integration.yml",
)


@pytest.mark.parametrize("name", _FILES_THAT_DESCRIBE_THE_SUITE)
def test_no_other_file_calls_make_test_hermetic_or_network_free(name: str) -> None:
    root = find_root(Path(__file__).resolve().parent)
    text = collapse(
        re.sub(r"^\s*#", "", (root / name).read_text(encoding="utf-8"), flags=re.M)
    )
    for claim in ("stays hermetic", "stay hermetic", "network-free"):
        assert claim not in text, f"{name} still says the suite {claim}"
    assert "first run" in text, f"{name} does not name the first-run download"


# What the guard below covers. It reads every tracked text file, tests/ included, for a
# sentence that says the repository's whole suite, or `make test`, is hermetic or
# network-free. Neither is quite true: the policy tests download the linters on their
# first run (AC-10.14), so such a claim holds only with the exception it names.
#
# Said of the whole suite it is refused wherever it is written. That is the adjective on
# "suite" or "test suite" after "the" or "a" or as a hyphenated compound; the whole,
# entire, full, unit or test suite said to be, run or stay either; and `make test`, or
# the `test:` target, said to be or to stay either. What it leaves alone: a claim about
# one module, a test, a fixture or a git environment, and "not network-free". The bare
# "suite" of a test module's docstring is that module's own, so inside tests/ the bare
# forms count for nothing and only the whole-suite forms are read; anywhere else the
# bare forms are claims about the whole suite as well.
#
# The sentences below are built from `_WORD` and `_FREE`, so this module quotes no claim
# for the scan to find in itself.
_WORD = "hermetic"
_FREE = "network-" + "free"

_SAID = rf"(?:{_WORD}(?:ally)?|{_FREE})"
_IS = r"(?:is|are|runs?|stays?|remains?|must\s+(?:be|stay|remain))"
_WHOLE = r"(?:whole|entire|full|unit|test)"

# Said of the whole suite, wherever it is written.
_WHOLE_SUITE_FORMS = [
    rf"\b(?:the|a)\s+{_WORD}[ -](?:test\s+)?suite\b",
    rf"\b{_WORD}[ -]test[ -]suite\b",
    rf"\b{_WORD}-suite\b",
    rf"\b{_FREE}\s+(?:test\s+)?suite\b",
    rf"\b{_WHOLE}\s+suite\s+{_IS}\s+{_SAID}",
    rf"\b(?:make\s+test|test:\s+target)\s+{_IS}\s+{_SAID}",
]
# The bare forms: a module sentence inside tests/, a claim about the whole suite
# elsewhere.
_BARE_SUITE_FORMS = [
    rf"\b{_WORD}\s+suite\b",
    rf"\bsuite\s+{_IS}\s+{_SAID}",
    rf"\bmust\s+stay\s+{_WORD}\b",
]
_CLAIM_IN_TESTS = re.compile("|".join(_WHOLE_SUITE_FORMS), re.IGNORECASE)
_CLAIM_OUTSIDE_TESTS = re.compile(
    "|".join(_WHOLE_SUITE_FORMS + _BARE_SUITE_FORMS), re.IGNORECASE
)


def _prose(text: str) -> str:
    """`text` as plain words: wrapped lines and comment markers joined, code ticks
    dropped."""
    joined = re.sub(r"\s*\n\s*(?:#\s*)?", " ", text)
    return re.sub(r"[`()]", "", joined)


def _suite_claims(text: str, *, in_tests: bool = False) -> list[str]:
    """Each place `text` calls the whole suite, or `make test`, hermetic or
    network-free.

    `in_tests` says `text` is a test module, where only the whole-suite forms are
    claims.
    """
    pattern = _CLAIM_IN_TESTS if in_tests else _CLAIM_OUTSIDE_TESTS
    return [match.group(0) for match in pattern.finditer(_prose(text))]


# Said of the whole suite: found wherever it is written.
_WHOLE_SUITE_SENTENCES = {
    "unit-suite-runs": f"the unit suite runs {_WORD}ally",
    "make-test-is": f"`make test` is {_WORD} and {_FREE}",
    "whole-suite-is": f"The whole suite is {_WORD}",
    "entire-suite-is": f"the entire suite is {_FREE}",
    "test-suite": f"a {_WORD} test suite",
    "the-suite": f"which the {_WORD} suite cannot guarantee",
    "compound": f"spec Section 10.1's {_WORD}-suite contract",
    "wrapped": f"# it exists because the {_WORD}\n# suite can fake az",
    "must-stay": f"(`make test`) must stay {_WORD}",
    "test-target": f"Makefile's `test:` target is {_WORD}: no docker",
    "network-free-suite": f"a {_FREE} suite",
}

# Said of a module: a claim outside tests/, a sentence about its own file inside them.
_MODULE_SENTENCES = {
    "suite-stays": f"committed files, so the suite stays {_WORD} -- the terraform init",
    "this-suite": f"container.sh drives docker, so this {_WORD} suite cannot run it",
    "suite-is": f"The suite is {_WORD} in the same ways `tests/test_transport.py` is",
    "bare-must-stay": f"the guard must stay {_WORD}",
}

# Not a claim about the suite, in tests/ or outside it.
_NOT_ABOUT_THE_SUITE = {
    "tests-stay": f"injectable so tests stay {_WORD}",
    "git-environment": f"{_WORD}_git_env keeps the git environment {_WORD}",
    "not-network-free": f"So `make test` is not {_FREE} on its first run",
    "one-test": f"so a {_WORD} test substitutes a fake there",
    "tested": f"here needs patching to be tested {_WORD}ally",
    "the-module": f"The module is {_WORD} in the same sense the sibling suites are",
    "module-suite": f"The unit suite drives this module {_WORD}ally through its "
    "explicit root",
    "titled": f"{_WORD.capitalize()} unit suite for `devcontainer_config.helpline`.",
}


@pytest.mark.parametrize("in_tests", [False, True], ids=["outside-tests", "in-tests"])
@pytest.mark.parametrize(
    "text", _WHOLE_SUITE_SENTENCES.values(), ids=list(_WHOLE_SUITE_SENTENCES)
)
def test_the_suite_claim_scan_finds_a_claim_about_the_whole_suite(
    text: str, in_tests: bool
) -> None:
    assert _suite_claims(text, in_tests=in_tests), f"not found: {text!r}"


@pytest.mark.parametrize(
    "text", _MODULE_SENTENCES.values(), ids=list(_MODULE_SENTENCES)
)
def test_the_suite_claim_scan_reads_the_suite_of_a_test_module_as_its_own(
    text: str,
) -> None:
    assert _suite_claims(text, in_tests=False), f"not found outside tests/: {text!r}"
    assert _suite_claims(text, in_tests=True) == [], f"found inside tests/: {text!r}"


@pytest.mark.parametrize("in_tests", [False, True], ids=["outside-tests", "in-tests"])
@pytest.mark.parametrize(
    "text", _NOT_ABOUT_THE_SUITE.values(), ids=list(_NOT_ABOUT_THE_SUITE)
)
def test_the_suite_claim_scan_leaves_alone_what_is_not_about_the_suite(
    text: str, in_tests: bool
) -> None:
    assert _suite_claims(text, in_tests=in_tests) == [], f"found: {text!r}"


@functools.cache
def _tracked_texts() -> tuple[tuple[str, str], ...]:
    """Each tracked text file as `(name, content)`; a symlink, a directory and a binary
    are not."""
    root = find_root(Path(__file__).resolve().parent)
    timeout = read_positive_seconds(_GUARD_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    texts = []
    for name in tracked_files(root, timeout=timeout):
        path = root / name
        if path.is_symlink() or not path.is_file():
            continue
        try:
            texts.append((name, path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    return tuple(texts)


def test_no_tracked_file_calls_the_suite_hermetic_or_network_free() -> None:
    offenders = [
        f"{name}: {claim}"
        for name, text in _tracked_texts()
        for claim in _suite_claims(text, in_tests=name.startswith("tests/"))
    ]
    assert not offenders, "the suite is called hermetic or network-free:\n" + "\n".join(
        offenders
    )


# `make test` runs `uv run --group dev pytest`, which creates the environment and
# installs the dev group on first use. What it does not install is this repository,
# hence the words.
_INSTALLS_NOTHING = re.compile(
    r"\bmake test\W+installs nothing\b(?! from this repository)", re.I
)


# kept apart, so this module quotes no claim of its own
_PHRASE = "installs " + "nothing"
_QUALIFIER = "from this repository"


@pytest.mark.parametrize(
    ("text", "found"),
    [
        (f"so `make test` {_PHRASE}, and the lint", True),
        ("so (`make test`) installs\n# nothing and uses no docker", True),
        (f"so `make test` {_PHRASE} {_QUALIFIER}, and", False),
        (f"so `make test` {_PHRASE} from\n# this repository, and", False),
        ("`make test` and `make validate` install nothing from it", False),
        ("The postcreate step installs nothing; everything is a feature", False),
    ],
    ids=[
        "bare",
        "wrapped",
        "qualified",
        "qualified-wrapped",
        "plural-verb",
        "other-subject",
    ],
)
def test_the_installs_nothing_scan_reads_the_words_that_follow(
    text: str, found: bool
) -> None:
    assert bool(_INSTALLS_NOTHING.search(_prose(text))) is found


def test_no_tracked_file_says_make_test_installs_nothing_without_saying_from_what() -> (
    None
):
    offenders = [
        f"{name}: {match.group(0)}"
        for name, text in _tracked_texts()
        for match in _INSTALLS_NOTHING.finditer(_prose(text))
    ]
    assert not offenders, "`make test` installs the dev group:\n" + "\n".join(offenders)


def _phony_targets(makefile_text: str) -> set[str]:
    """Every target named in the (possibly backslash-continued) `.PHONY` list.

    `.PHONY:` in this Makefile spans several lines joined with a trailing
    `\\`; a line-by-line split would only see the first line's targets. The
    whole block, up to the next line that starts a new statement, is
    collapsed into one string first so `.split()` sees every target once.
    """
    match = re.search(
        r"^\.PHONY:(.*?)(?=^\S|\Z)", makefile_text, re.MULTILINE | re.DOTALL
    )
    assert match is not None, "no .PHONY declaration found in Makefile"
    return set(match.group(1).replace("\\\n", " ").split())


def _validate_prerequisites(makefile_text: str) -> set[str]:
    """The prerequisite set on the `validate:` target line."""
    match = re.search(r"^validate:(.*)$", makefile_text, re.MULTILINE)
    assert match is not None, "no validate target found in Makefile"
    return set(match.group(1).split())


def _test_recipe_body(makefile_text: str) -> str:
    """The recipe lines (tab-indented) that follow the `test:` target header."""
    match = re.search(r"^test:.*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE)
    assert match is not None, "no test target found in Makefile"
    return match.group(1)


def _coverage_recipe_body(makefile_text: str) -> str:
    """The recipe lines (tab-indented) that follow the `coverage:` target header."""
    match = re.search(r"^coverage:.*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE)
    assert match is not None, "no coverage target found in Makefile"
    return match.group(1)


def _pytest_recipe_body(makefile_text: str, target: str) -> str:
    """The recipe body of the `test` or `coverage` target, by name.

    Both targets run `$(PYTEST)`; the OFF_MACHINE_TOKENS sweep below pins
    both of them, so one dispatcher names the recipe each parametrized case
    sweeps instead of the sweep reaching into per-target helpers directly.
    """
    bodies = {
        "test": _test_recipe_body(makefile_text),
        "coverage": _coverage_recipe_body(makefile_text),
    }
    assert target in bodies, f"no pytest recipe known for target {target!r}"
    return bodies[target]


def _lint_secrets_recipe_body(makefile_text: str) -> str:
    """The recipe lines (tab-indented) that follow the `lint-secrets:` target header."""
    match = re.search(r"^lint-secrets:.*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE)
    assert match is not None, "no lint-secrets target found in Makefile"
    return match.group(1)


def _help_recipe_body(makefile_text: str) -> str:
    """The recipe lines (tab-indented) that follow the `help:` target header."""
    match = re.search(r"^help:.*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE)
    assert match is not None, "no help target found in Makefile"
    return match.group(1)


def _cert_status_recipe_body(makefile_text: str) -> str:
    """The recipe lines (tab-indented) that follow the `cert-status:` target header.

    E6-F1-S1-T2's own addition to this Makefile.
    """
    match = re.search(r"^cert-status:.*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE)
    assert match is not None, "no cert-status target found in Makefile"
    return match.group(1)


def _connect_recipe_body(makefile_text: str) -> str:
    """The recipe lines (tab-indented) that follow the `connect-start:` target header.

    E6-F2-S1-T4's own addition: the `connect-start` recipe resolves the
    instance and dispatches on the engine's kind (with `DEVCONTAINER_TRANSPORT`
    surviving as a guard on that dispatch) instead of running `$(TUNNEL_SH)`
    unconditionally.
    """
    match = re.search(r"^connect-start:.*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE)
    assert match is not None, "no connect-start target found in Makefile"
    return match.group(1)


def _shell_env_example_text() -> str:
    """The repository root `shell.env.example`, read fresh for every call.

    Not cached at module scope, for the same reason `_makefile_text`
    (tests/conftest.py) is not: a cached value would let one test's assertion
    about the file's content leak into another's failure message instead of
    each test reading the file it is actually asserting about.
    """
    root = find_root(Path(__file__).resolve().parent)
    return (root / "shell.env.example").read_text(encoding="utf-8")


def _remote_docker_engine_block(shell_env_example_text: str) -> str:
    """The `Remote docker engine` commented block of `shell.env.example`.

    Bounded by its own banner heading and the next `#####...` banner (or end
    of file, since this is currently the file's last section), so a line
    added inside the block is picked up without the match widening into an
    unrelated section.
    """
    match = re.search(
        r"^#{10,}\n# Remote docker engine.*?\n#{10,}\n(.*?)(?=^#{10,}\n|\Z)",
        shell_env_example_text,
        re.MULTILINE | re.DOTALL,
    )
    assert match is not None, (
        "no 'Remote docker engine' block found in shell.env.example"
    )
    return match.group(1)


def _prerequisites_row(makefile_text: str, label: str) -> str:
    """The second column of the PREREQUISITES row whose first column is `label`.

    Matched against the literal `@printf '  %-23s %s\\n' "<label>" "<row>"`
    line the `help` recipe renders that row from, not against `make help`'s
    rendered output, so this holds regardless of terminal width or color
    support on the machine running the test. The returned text may still
    carry `$(NAME)` Make-variable references; pass it through
    `_resolve_make_refs` before asserting on its rendered content.

    A row too long for one line goes on in the lines that follow it with an empty first
    column, which the reader sees as the same row, so they are joined to it with the
    three spaces the row puts between its parts.
    """
    help_body = _help_recipe_body(makefile_text)
    pattern = re.compile(
        r"^\t@printf '  %-23s %s\\n' \"" + re.escape(label) + r"\"\s+\"([^\"]*)\"$",
        re.MULTILINE,
    )
    match = pattern.search(help_body)
    assert match is not None, (
        f"no PREREQUISITES row found for {label!r} in the help recipe"
    )
    continuation = re.compile(r"\t@printf '  %-23s %s\\n' \"\"\s+\"([^\"]*)\"\n")
    row = match.group(1)
    position = match.end() + 1
    while (more := continuation.match(help_body, position)) is not None:
        row += "   " + more.group(1)
        position = more.end()
    return row


def _row_tool_names(row: str) -> list[str]:
    """The leading comma-separated tool list a PREREQUISITES row's second column opens
    with.

    E.g. `"uv, zsh   uv: brew install uv   zsh: ..."` -> `["uv", "zsh"]`. This
    is the one place a PREREQUISITES row's tool list is parsed, so a test that
    derives its expected tools from a row (rather than repeating them as a
    separate literal) cannot silently drift from what the row actually names.
    """
    match = re.match(r"^([A-Za-z0-9_]+(?:,\s*[A-Za-z0-9_]+)*)\s{2,}", row)
    assert match is not None, (
        f"PREREQUISITES row {row!r} has no leading comma-separated tool list"
    )
    return [name.strip() for name in match.group(1).split(",")]


def _install_hint(makefile_text: str, tool: str, recipe: str | None = None) -> str:
    """The real `Install it: ...` text the guard of `recipe` prints for `tool`.

    `recipe` is the body of the `test:` recipe unless a caller names another, the
    `coverage:` recipe, which carries its own copy of the guard. Read out of the recipe
    body's `case` dispatch (not repeated as a literal here), then resolved through
    `_resolve_make_refs` against the same `TEST_INSTALL_HINT_<tool>` variable the
    PREREQUISITES row reads, so a test asserting on this string can never fall out of
    sync with what the guard actually prints.
    """
    body = _test_recipe_body(makefile_text) if recipe is None else recipe
    pattern = re.compile(re.escape(tool) + r"\)\s+hint=\"(.+?)\"\s*;;")
    match = pattern.search(body)
    assert match is not None, (
        f"no install hint found for {tool!r} in the recipe's guard"
    )
    return _resolve_make_refs(makefile_text, match.group(1))


def _guard_loop_tools(makefile_text: str, recipe: str) -> list[str]:
    """The tool list the `test:` recipe's `for tool in ...; do` guard loop iterates.

    Parsed from the recipe body itself and resolved through
    `_resolve_make_refs` against `TEST_PREREQUISITE_TOOLS`, so a test
    asserting on it can never drift from what the guard loop actually
    iterates.
    """
    match = re.search(r"for tool in (\S+); do", recipe)
    assert match is not None, (
        "no `for tool in ...; do` guard loop found in the test recipe"
    )
    return _resolve_make_refs(makefile_text, match.group(1)).split()


def _minimal_path_missing_tool(tool: str, tmp_path: Path) -> str:
    """A `PATH` naming exactly the tools the `test:` recipe needs, minus `tool`.

    Built as one temp directory of symlinks (to every `TEST_PREREQUISITE_TOOLS`
    entry other than `tool`, plus `_UNGUARDED_RECIPE_UTILITIES`) rather than
    by removing a directory from the real `PATH`. Subtracting a directory is
    host-layout dependent: on a host where `zsh` and `make` share `/usr/bin`,
    removing that one directory also removes `make`; on a host with `/usr/bin`
    and `/bin` both listing the same binaries (usr-merge), the tool stays
    resolvable through the surviving duplicate entry. A from-scratch minimal
    directory has neither failure mode, because only the tools this helper
    explicitly symlinks are ever resolvable in it.
    """
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for other in (*TEST_PREREQUISITE_TOOLS, *_UNGUARDED_RECIPE_UTILITIES):
        if other == tool:
            continue
        _link_one_name_of(bin_dir, other)
    doctored_path = str(bin_dir)
    for name in _names_of(tool):
        assert shutil.which(name, path=doctored_path) is None, (
            f"{name!r} is unexpectedly resolvable inside a minimal PATH built without "
            f"{tool!r}"
        )
    return doctored_path


def _names_of(tool: str) -> tuple[str, ...]:
    """Every name `tool` is found under, which is the tool's own name unless it has
    others."""
    return _NAMES_OF_A_TOOL.get(tool, (tool,))


def _link_one_name_of(bin_dir: Path, tool: str) -> str:
    """A link in `bin_dir` to `tool`, under the first of its names this machine has.

    Returns the name the link has. The machine running the suite must have the tool
    under one of its names, as `make test` itself requires.
    """
    for candidate in _names_of(tool):
        found = shutil.which(candidate)
        if found is not None:
            (bin_dir / candidate).symlink_to(found)
            return candidate
    raise AssertionError(
        f"{tool} must be installed on the machine running this test suite"
    )


# The variable and the default of the timeout every real `make` run in this file is
# bounded by, unless the caller names a variable of its own.
_GUARD_TIMEOUT_ENV_VAR = "MAKEFILE_GUARD_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0


def _run_make(
    target: str,
    *,
    env: dict[str, str],
    timeout_env_var: str,
    arguments: Sequence[str] = (),
) -> subprocess.CompletedProcess[str]:
    """Shells out to `make <target> <arguments>` from the repository root with `env`,
    bounded by a configurable timeout read from `timeout_env_var`
    (CLAUDE.md: no hardcoded timeouts).

    Shared by every test in this file that proves a recipe's fail-fast behavior by
    actually running it end to end, rather than only inspecting its source text:
    `test_test_recipe_guard_fails_fast_when_a_tool_is_absent` and
    `test_connect_recipe_rejects_an_unrecognized_transport` each carried their own copy
    of this `find_root` + `shutil.which("make")` + timeout-resolution + `subprocess.run`
    scaffold before this extraction (test_review DRY finding, E6-F2-S1-T4 round 2),
    following the same "single source of truth" discipline `_makefile_text` and
    `_resolve_make_refs` already apply to Makefile-variable resolution.

    The recipe gets no standard input, so a prompt in it ends at once and never waits
    on the terminal of the run that holds this case.
    """
    root = find_root(Path(__file__).resolve().parent)
    make_path = shutil.which("make")
    assert make_path is not None, (
        "make must be installed on the machine running this test suite"
    )
    timeout_seconds = read_positive_seconds(timeout_env_var, _DEFAULT_TIMEOUT_SECONDS)
    return subprocess.run(
        [make_path, target, *arguments],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        check=False,
        timeout=timeout_seconds,
    )


def test_test_target_is_phony() -> None:
    """AC-FUNC-003 / AC-TEST-001: `test` is declared `.PHONY`."""
    assert "test" in _phony_targets(_makefile_text())


def test_validate_requires_lint_and_test() -> None:
    """AC-FUNC-004 / AC-TEST-002: `validate`'s prerequisites are exactly these two.

    Asserted as set equality, not membership, so both a removal and an
    unexpected addition fail this test.
    """
    assert _validate_prerequisites(_makefile_text()) == {"lint", "test"}


@pytest.mark.parametrize("token", OFF_MACHINE_TOKENS)
@pytest.mark.parametrize("target", ["test", "coverage"])
def test_test_recipe_has_no_off_machine_token(target: str, token: str) -> None:
    """AC-FUNC-005 / AC-TEST-003: neither pytest recipe reaches off this machine.

    Parametrized over `test` and `coverage` together: both run `$(PYTEST)`
    on this host, so both are held to the same hermetic contract (the
    coverage recipe's expanded pytest command carries no container engine,
    cloud CLI, remote shell or HTTP token either).
    """
    recipe = _pytest_recipe_body(_makefile_text(), target)
    assert token not in recipe.lower()


def test_lint_secrets_recipe_forwards_range_variable_to_the_cli() -> None:
    """AC-FUNC-006: `make lint-secrets RANGE=<a>..<b>` forwards RANGE to `--range`."""
    recipe = _lint_secrets_recipe_body(_makefile_text())
    assert "RANGE" in recipe
    assert "--range" in recipe


def test_help_documents_the_range_form_of_lint_secrets() -> None:
    """AC-DOC-001: `make help` describes the range form of `make lint-secrets`."""
    help_recipe = _help_recipe_body(_makefile_text())
    lint_secrets_rows = [
        line for line in help_recipe.splitlines() if '"make lint-secrets"' in line
    ]
    assert len(lint_secrets_rows) == 1
    assert "RANGE" in lint_secrets_rows[0]


def test_help_secrets_section_uses_the_certificates_heading() -> None:
    """E4-F4-S1-T1 AC-FUNC-001: the secrets section heading matches spec Section 14.1.

    Renamed from "SECRETS AND CREDENTIALS" to "SECRETS AND CERTIFICATES" so
    the heading itself already reads the way spec Section 14.1 has it,
    ahead of `make cert-status` (E6-F1-S1-T2) landing under the same
    heading.
    """
    help_recipe = _help_recipe_body(_makefile_text())
    assert "SECRETS AND CERTIFICATES" in help_recipe
    assert "SECRETS AND CREDENTIALS" not in help_recipe


def test_help_quality_section_carries_test_and_lint_secrets_rows() -> None:
    """E4-F4-S1-T1 AC-FUNC-001: QUALITY carries `make test` and `make lint-secrets`
    rows."""
    help_recipe = _help_recipe_body(_makefile_text())
    assert '"make test"' in help_recipe
    assert '"make lint-secrets"' in help_recipe


# ---------------------------------------------------------------------------
# The `coverage` target (Track A task-runner encapsulation): CI's coverage
# gate as a Makefile target, so the exact coverage command CI runs lives in
# exactly one place and a local run reproduces a red CI step verbatim. The
# recipe reuses $(PYTEST) -- the same runner and prerequisite guard `test`
# uses -- rather than restating the pytest command, and expands the package
# path and fail-under flag CI's step used to inline; those two constants are
# imported from tests/test_ci_workflow.py, which owns their pyproject parity
# comments, so CI step, Makefile recipe and pyproject cannot name different
# trees or thresholds.
# ---------------------------------------------------------------------------


def test_coverage_target_is_phony() -> None:
    """`coverage` is declared `.PHONY`, the same as every other command target."""
    assert "coverage" in _phony_targets(_makefile_text())


def test_coverage_recipe_expands_pytest_with_the_cov_gate() -> None:
    """The coverage recipe is the exact CI coverage command, through $(PYTEST).

    It also names the workers, which the parallel suite takes from `PYTEST_WORKERS`, and
    ends with the gate, which is the floor for the whole suite and none for a slice
    (`tests/test_shard_make.py` runs both).
    """
    recipe = _coverage_recipe_body(_makefile_text())
    sources = " ".join(f"--cov={path}" for path in _PACKAGE_COVERAGE_PATHS)
    expected = f"$(PYTEST) -n $(PYTEST_WORKERS) {sources} $(COVERAGE_GATE)"
    assert expected in recipe, (
        f"the coverage recipe must expand to {expected!r}; recipe was: {recipe!r}"
    )


def test_coverage_recipe_reuses_pytest_instead_of_restating_the_command() -> None:
    """No second pytest command line: the recipe goes through $(PYTEST) only."""
    recipe = _coverage_recipe_body(_makefile_text())
    assert "$(PYTEST)" in recipe
    assert "uv run" not in recipe, (
        "the coverage recipe must not restate the uv invocation PYTEST already names"
    )


def test_coverage_recipe_guards_the_prerequisite_tools_before_pytest() -> None:
    """The coverage run passes the same tool guard `test` passes, in the same order."""
    recipe = _coverage_recipe_body(_makefile_text())
    guard_index = recipe.find('command -v "$$tool"')
    pytest_index = recipe.index("$(PYTEST)")
    assert guard_index != -1, (
        'no `command -v "$$tool"` guard loop found in the coverage recipe'
    )
    assert guard_index < pytest_index, (
        "the guard loop must precede the $(PYTEST) invocation"
    )
    loop = re.search(r"for tool in (\S+); do", recipe)
    assert loop is not None, (
        "no `for tool in ...; do` guard loop found in the coverage recipe"
    )
    assert _resolve_make_refs(_makefile_text(), loop.group(1)) == " ".join(
        TEST_PREREQUISITE_TOOLS
    ), "the coverage guard must iterate the same TEST_PREREQUISITE_TOOLS `test` guards"


def test_coverage_help_row_advertised_once_in_quality() -> None:
    help_recipe = _help_recipe_body(_makefile_text())
    coverage_rows = [
        line for line in help_recipe.splitlines() if '"make coverage"' in line
    ]
    assert len(coverage_rows) == 1, "make help must advertise coverage exactly once"
    assert '"host"' in coverage_rows[0]


# ---------------------------------------------------------------------------
# The suite runs in parallel: pytest-xdist comes from the dev group, and `test` and
# `coverage` hand pytest the same `-n`, from one variable that has a default and a help
# row. `PYTEST` stays the bare command, so a run by hand is serial.
# ---------------------------------------------------------------------------


def test_the_suite_runs_in_parallel_through_one_variable_that_has_a_default() -> None:
    """Without the plugin pytest rejects `-n`; without the variable the count is fixed
    or absent."""
    makefile = _makefile_text()
    pyproject = tomllib.loads(
        (find_root(Path(__file__).resolve().parent) / "pyproject.toml").read_text(
            encoding="utf-8"
        )
    )
    dev = pyproject["dependency-groups"]["dev"]
    assert isinstance(dev, list)
    assert any(re.match(r"pytest-xdist\b", str(requirement)) for requirement in dev), (
        f"the dev group lacks pytest-xdist, which provides `-n`: {dev}"
    )
    default = re.search(r"^PYTEST_WORKERS \?= (\S+)\s*$", makefile, re.MULTILINE)
    assert default is not None, "PYTEST_WORKERS has no `?=` default in the Makefile"
    for target in ("test", "coverage"):
        recipe = _pytest_recipe_body(makefile, target)
        assert "$(PYTEST) -n $(PYTEST_WORKERS) " in recipe, (
            f"the {target} recipe does not hand pytest `-n $(PYTEST_WORKERS)`: "
            f"{recipe!r}"
        )
    assert re.search(
        r"^PYTEST \?= uv run --group dev pytest\s*$", makefile, re.MULTILINE
    ), "PYTEST stays the bare command, so a run by hand is serial"
    row = re.search(
        r'row "PYTEST_WORKERS=<n>"\s+""\s+"([^"]*)"', _help_recipe_body(makefile)
    )
    assert row is not None, "make help has no OPTIONS row for PYTEST_WORKERS"
    assert f"Default {default.group(1)}" in row.group(1), (
        "the row does not say the default"
    )


# ---------------------------------------------------------------------------
# The prose gate (Track A): `lint-prose` in the lint composition and
# .PHONY, the `PROSE_FILES` derivation, and the checker on disk.
# The checker's behavior is pinned in tests/test_prose_style.py; this file
# is the established home for the Makefile wiring (the same role
# `test_lint_secrets_recipe_forwards_range_variable_to_the_cli` and
# `test_validate_requires_lint_and_test` play for their targets).
# ---------------------------------------------------------------------------


def test_lint_composition_carries_the_prose_gate_between_spell_and_secrets() -> None:
    """lint runs the prose gate after lint-spell and before lint-secrets."""
    match = re.search(r"^lint:(.*)$", _makefile_text(), re.MULTILINE)
    assert match is not None, "no lint target found in Makefile"
    prerequisites = match.group(1).split()
    assert "lint-prose" in prerequisites, "the lint composition must run the prose gate"
    assert "lint-secrets" in prerequisites, (
        "the lint composition must keep the secrets scan"
    )
    assert "lint-spell" in prerequisites, (
        "the lint composition must keep the spelling pass"
    )
    assert (
        prerequisites.index("lint-spell")
        < prerequisites.index("lint-prose")
        < prerequisites.index("lint-secrets")
    ), "lint-prose must sit after lint-spell and before lint-secrets"


def test_lint_prose_target_is_phony() -> None:
    assert "lint-prose" in _phony_targets(_makefile_text())


def test_lint_prose_recipe_runs_the_checker_over_prose_files() -> None:
    """The target executes .devcontainer/lint-prose.py over $(PROSE_FILES), nothing
    else."""
    recipe = _target_recipe_body(_makefile_text(), "lint-prose")
    assert "python3 .devcontainer/lint-prose.py $(PROSE_FILES)" in recipe


def test_prose_files_is_every_tracked_file() -> None:
    """PROSE_FILES is git's own list of tracked files: no find, no exclusion."""
    match = re.search(r"^PROSE_FILES \?= (.+)$", _makefile_text(), re.MULTILINE)
    assert match is not None, "no PROSE_FILES derivation found in Makefile"
    assert match.group(1) == "$(shell git ls-files)"


def test_prose_checker_exists_beside_its_json_sibling() -> None:
    root = find_root(Path(__file__).resolve().parent)
    assert (root / ".devcontainer" / "lint-prose.py").is_file()
    assert (root / ".devcontainer" / "lint-json.py").is_file(), (
        "lint-prose.py follows lint-json.py's register; the sibling must stay"
    )


@pytest.mark.parametrize("tool", TEST_PREREQUISITE_TOOLS)
def test_prerequisites_test_row_names_the_tool(tool: str) -> None:
    """E3-F2-S2-T5 AC-DOC-001 / AC-TEST-001: the `test` PREREQUISITES row names `uv` and
    `zsh`."""
    row = _prerequisites_row(_makefile_text(), "test")
    assert tool in _row_tool_names(row)


def test_prerequisites_test_row_gives_macos_and_linux_zsh_install_commands() -> None:
    """E3-F2-S2-T5 AC-DOC-001: the `test` row gives a Homebrew and an apt-get command
    for zsh."""
    makefile_text = _makefile_text()
    row = _resolve_make_refs(makefile_text, _prerequisites_row(makefile_text, "test"))
    assert "brew install zsh" in row
    assert "apt-get install -y zsh" in row


def test_test_recipe_guards_every_prerequisite_tool_before_pytest() -> None:
    """E3-F2-S2-T5 AC-FUNC-001/AC-TEST-002: one guard loop covers every tool, before
    `$(PYTEST)`."""
    text = _makefile_text()
    tools = _row_tool_names(_prerequisites_row(text, "test"))
    assert tools, "the test PREREQUISITES row named no tools to guard"
    recipe = _test_recipe_body(text)
    pytest_index = recipe.index("$(PYTEST)")
    guard_index = recipe.find('command -v "$$tool"')
    assert guard_index != -1, (
        'no single `command -v "$$tool"` guard loop found in the test recipe'
    )
    assert guard_index < pytest_index, (
        "the guard loop must precede the $(PYTEST) invocation"
    )
    loop_tools = _guard_loop_tools(text, recipe)
    assert loop_tools == tools, (
        "the guard loop must iterate exactly the tools named in the PREREQUISITES row, "
        f"in the same order: loop={loop_tools!r} row={tools!r}"
    )


@pytest.mark.parametrize("tool", TEST_PREREQUISITE_TOOLS)
def test_test_recipe_guard_fails_fast_when_a_tool_is_absent(
    tool: str, tmp_path: Path
) -> None:
    """E3-F2-S2-T5 AC-FUNC-001/002 / AC-TEST-004: the guard names the missing tool and
    its fix."""
    makefile_text = _makefile_text()
    hint = _install_hint(makefile_text, tool)
    env = dict(os.environ)
    env["PATH"] = _minimal_path_missing_tool(tool, tmp_path)
    # A bounded safety net, not a readiness wait: this recipe is asserted to fail
    # inside its guard loop, before `$(PYTEST)` ever runs, so it normally returns
    # in well under a second. If the guard regressed and let `$(PYTEST) tests` run
    # for real, that invocation collects this very test file again and recurses
    # without limit; the timeout turns that into a fast, clear failure instead of
    # a runaway process tree. Configurable so a slower CI runner is not penalized
    # by a bound tuned for a developer's machine (CLAUDE.md: no hardcoded
    # timeouts), following the pattern in tests/test_hostprobe.py.
    result = _run_make("test", env=env, timeout_env_var=_GUARD_TIMEOUT_ENV_VAR)
    combined = result.stdout + result.stderr
    assert result.returncode != 0, (
        f"make test must fail fast when {tool!r} is absent from PATH"
    )
    assert tool in combined, f"the failure output must name the missing tool {tool!r}"
    assert hint in combined, (
        f"the failure output must carry the install command for {tool!r}"
    )
    assert "passed" not in combined and "failed" not in combined, (
        "pytest must never run (partially or fully) when a prerequisite tool is missing"
    )


@pytest.mark.parametrize("tool", TEST_PREREQUISITE_TOOLS)
def test_coverage_recipe_guard_fails_fast_when_a_tool_is_absent(
    tool: str, tmp_path: Path
) -> None:
    """The coverage run has its own copy of the guard, so each of its arms is run, jq
    included."""
    makefile_text = _makefile_text()
    hint = _install_hint(makefile_text, tool, _coverage_recipe_body(makefile_text))
    env = dict(os.environ)
    env["PATH"] = _minimal_path_missing_tool(tool, tmp_path)

    result = _run_make("coverage", env=env, timeout_env_var=_GUARD_TIMEOUT_ENV_VAR)

    combined = result.stdout + result.stderr
    assert result.returncode != 0, (
        f"make coverage must fail fast when {tool!r} is absent"
    )
    assert tool in combined, f"the failure output must name the missing tool {tool!r}"
    assert hint, f"the coverage guard prints no install command for {tool!r}"
    assert hint in combined, (
        f"the failure output must carry the install command for {tool!r}"
    )
    assert "passed" not in combined and "failed" not in combined, (
        "pytest must never run when a prerequisite tool is missing"
    )


@pytest.mark.parametrize("recipe", ["test", "coverage"])
@pytest.mark.parametrize("name", _NAMES_OF_A_TOOL["timeout"])
def test_either_name_of_the_timeout_command_satisfies_the_guard(
    recipe: str, name: str, tmp_path: Path
) -> None:
    """The tests need a command that ends a process at a time limit, which coreutils
    installs as `timeout` or as `gtimeout`, so a machine that has the one is not refused
    for lacking the other. `PYTEST` is `true`, so a guard that passes ends the run
    without starting the suite."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in (*TEST_PREREQUISITE_TOOLS, *_UNGUARDED_RECIPE_UTILITIES, "true"):
        if tool != "timeout":
            _link_one_name_of(bin_dir, tool)
    stand_in = shutil.which("true")
    assert stand_in is not None, (
        "true must be installed on the machine running this suite"
    )
    (bin_dir / name).symlink_to(stand_in)
    for other in set(_names_of("timeout")) - {name}:
        assert shutil.which(other, path=str(bin_dir)) is None
    env = {**os.environ, "PATH": str(bin_dir), "PYTEST": "true"}

    result = _run_make(recipe, env=env, timeout_env_var=_GUARD_TIMEOUT_ENV_VAR)

    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "is not installed" not in combined


def test_the_help_row_and_the_guard_give_one_timeout_install_command() -> None:
    makefile_text = _makefile_text()
    hint = _install_hint(makefile_text, "timeout")
    row = _resolve_make_refs(makefile_text, _prerequisites_row(makefile_text, "test"))

    assert "coreutils" in hint
    assert f"timeout (or gtimeout): {hint}" in row, (
        "the help row says the same command the guard prints, and that either name "
        "counts"
    )


# ---------------------------------------------------------------------------
# E6-F1-S1-T2: the `cert-status` target this task adds, its `.PHONY` entry,
# and its `make help` row. The help text reports the two roles `make
# cert-status` actually renders -- `client` and `ca` -- rather than spec
# Section 14.1's three-role wording verbatim: the server certificate is
# never persisted under `~/.docker/certs/<instance>/` (certs.py's own module
# docstring, `docs/environment-files.md`'s "Certificate expiry warning"
# section), so a help row promising server-expiry monitoring the command
# cannot perform would mislead the operator (code_review, E6-F1-S1-T2,
# BLOCKING 1/2). AC-TEST-004 is satisfied against the reconciled text so
# the target and the help surface cannot drift from each other.
# ---------------------------------------------------------------------------


def test_cert_status_target_is_phony() -> None:
    assert "cert-status" in _phony_targets(_makefile_text())


def test_cert_status_recipe_invokes_the_certs_status_module() -> None:
    """The target shells out to `devcontainer_config.certs status` -- this task's own
    Changes Manifest addition -- never a second, ad hoc report implementation
    duplicated into the Makefile."""
    recipe = _cert_status_recipe_body(_makefile_text())
    assert "devcontainer_config.certs status" in recipe
    assert "PYTHONPATH=$(PYTHON_SRC_PATH)" in recipe


def test_cert_status_help_row_matches_the_two_roles_the_command_reports() -> None:
    help_recipe = _help_recipe_body(_makefile_text())
    cert_status_rows = [
        line for line in help_recipe.splitlines() if '"make cert-status"' in line
    ]
    assert len(cert_status_rows) == 1
    assert '"host"' in cert_status_rows[0]
    assert "Client and CA expiry per instance." in cert_status_rows[0]


# ---------------------------------------------------------------------------
# E6-F2-S1-T4 delivered the `connect` recipe's dispatch; the F1 fix (the
# defect real E2E against a Windows ssh endpoint found) made the engine's
# own kind the selector: an unset DEVCONTAINER_TRANSPORT used to default to
# ssm, so `make connect-start INSTANCE=<ssh-engine>` refused and pushed the
# variable onto every ssh-engine invocation. The recipe now reads the kind
# through rd_engine_kind and routes on it; the variable is a guard that must
# agree with the kind when set. These assertions are against the Makefile's
# dispatch wiring only -- the source-side arguments and fail-fast behavior
# devcontainer_config.forwards is already responsible for -- never against
# invoking either branch for real.
# ---------------------------------------------------------------------------

# `make connect-start` shells out with a bogus DEVCONTAINER_TRANSPORT value in a
# real subprocess; bounded so a regression that makes the recipe hang (rather
# than exit fast in its `*` branch) fails this test instead of the run.
# Configurable per CLAUDE.md's no-hardcoded-timeouts rule; see
# MAKEFILE_GUARD_TEST_TIMEOUT_SECONDS above for the identical rationale.
_CONNECT_REJECT_TEST_TIMEOUT_SECONDS_ENV_VAR = "MAKEFILE_CONNECT_TEST_TIMEOUT_SECONDS"


def test_connect_recipe_opens_through_forwards_and_names_the_transport_guard() -> None:
    """AC-FUNC-001 / AC-TEST-001: the recipe reads DEVCONTAINER_TRANSPORT (as
    the guard on the kind dispatch) and names both routes through their
    existing Make variables, never a duplicated literal path or module name.
    """
    text = _makefile_text()
    recipe = _connect_recipe_body(text)
    assert "DEVCONTAINER_TRANSPORT" in recipe
    assert "$(TUNNEL_SH)" not in recipe, (
        "the ssh branch was removed at cutover (E7-F1-S1-T1); $(TUNNEL_SH) no longer "
        "exists"
    )
    for identifier in _removed_identifiers():
        assert identifier not in text, (
            f"the Makefile must not reference {identifier!r}, deleted at cutover"
        )
    assert "devcontainer_config.forwards open" in recipe, (
        "the connect dispatch must go through devcontainer_config.forwards, "
        "which opens the forward as a background daemon and confirms it"
    )
    assert "devcontainer_config.transport" not in recipe, (
        "the recipe must not invoke the transport directly: the daemon's "
        "spawn, readiness poll and record live in devcontainer_config.forwards"
    )
    assert "general-dev" not in recipe, (
        "the recipe must never carry a literal 'general-dev' substring "
        "(AC-FUNC-003: no prefix arithmetic on REMOTE_DOCKER_CONTEXT)"
    )


def _remote_docker_context_prefix_owner() -> str:
    """Dotted name of the function that owns REMOTE_DOCKER_CONTEXT
    prefix-stripping logic, derived from the live object (not restated as a
    literal) so a future rename of `docker_context_prefix` breaks this
    helper's callers instead of leaving them pointed at a stale name.
    """
    return f"{instances.__name__}.{instances.docker_context_prefix.__qualname__}"


def _remote_docker_context_prefix_diagnostic() -> str:
    """The exact message `test_connect_recipe_passes_the_resolved_context_variable`
    asserts on REMOTE_DOCKER_CONTEXT# regression, naming the current owner of
    the prefix-stripping logic. Single-sourced here so the assertion that uses
    it and the guard that checks its wording can never drift apart.
    """
    return (
        "the recipe must not strip a prefix off REMOTE_DOCKER_CONTEXT to "
        f"derive the context name; {_remote_docker_context_prefix_owner()} already "
        "owns that logic"
    )


def test_connect_recipe_passes_the_resolved_context_variable() -> None:
    """AC-FUNC-003: the ssm branch passes `--context "$(REMOTE_CONTEXT)"`,
    reusing the existing Makefile variable, rather than reconstructing the
    instance name by stripping a literal prefix off REMOTE_DOCKER_CONTEXT
    (the standards violation the rejected E6-F2-S1-T3 amendment carried).
    """
    recipe = _connect_recipe_body(_makefile_text())
    assert 'ctx="$(REMOTE_CONTEXT)"' in recipe, (
        "the unnamed-target default must reuse the parse-time $(REMOTE_CONTEXT) "
        "variable, resolved into ctx and dispatched as-is"
    )
    assert "REMOTE_DOCKER_CONTEXT#" not in recipe, (
        _remote_docker_context_prefix_diagnostic()
    )


def test_context_prefix_assertion_message_names_the_current_prefix_owner() -> None:
    """AC-FUNC-001/002: the constant `transport.py` used to derive the docker
    context prefix from was deleted in favor of
    `devcontainer_config.instances.docker_context_prefix`. Two independent
    checks: (1) this file's own source text must no longer reference the
    deleted constant anywhere (a genuine whole-file search, since the deleted
    symbol has no legitimate reason to appear here at all); and (2) the
    diagnostic message `test_connect_recipe_passes_the_resolved_context_variable`
    actually raises on a REMOTE_DOCKER_CONTEXT# regression -- obtained by
    calling `_remote_docker_context_prefix_diagnostic()`, the single function
    that builds both that assertion's message and this guard's expectation --
    must name the current owner. Scoping the second check to that message
    (rather than this whole file's source, which also contains this
    docstring's own prose) means a diagnostic reworded to drop the owner name
    fails this guard instead of being satisfied by unrelated text elsewhere in
    the file. The deleted constant's name is assembled from two halves below
    so this guard's own source does not trip its own search term.
    """
    source = Path(__file__).read_text(encoding="utf-8")
    deleted_symbol = "CONTEXT_NAME" + "_PREFIX"
    assert deleted_symbol not in source, (
        f"this file must not reference the deleted transport.{deleted_symbol} symbol"
    )
    owner = _remote_docker_context_prefix_owner()
    diagnostic = _remote_docker_context_prefix_diagnostic()
    assert owner in diagnostic, (
        f"the REMOTE_DOCKER_CONTEXT# diagnostic message must name {owner!r} "
        "as the current owner of the prefix-stripping logic"
    )


def test_connect_recipe_dispatches_by_engine_kind_when_the_selector_is_unset() -> None:
    """An unset DEVCONTAINER_TRANSPORT dispatches on the engine's kind, and both routes
    exist.

    The selector began as the dispatch itself: unset meant ssm, so
    `make connect-start INSTANCE=<ssh-engine>` refused and every ssh-engine
    invocation had to carry the variable -- the F1 defect real E2E against a
    Windows ssh endpoint found. The recipe now reads the resolved engine's
    kind through rd_engine_kind and routes on it, so an unset selector runs
    the route the engine itself names; the variable survives only as a
    guard. Asserted against the recipe source, never by invoking either
    route, which needs a real endpoint or real AWS state.
    """
    recipe = _connect_recipe_body(_makefile_text())
    assert 'transport="$${DEVCONTAINER_TRANSPORT:-}"' in recipe, (
        "an unset DEVCONTAINER_TRANSPORT must select nothing: the kind "
        "dispatch alone decides, so the read must not substitute a default"
    )
    assert 'kind="$$(rd_engine_kind)"' in recipe, (
        "the dispatch must read the engine's kind through rd_engine_kind, "
        "the one predicate, off the address block resolution exported"
    )
    assert 'case "$$route"' in recipe, (
        "the routing decision must land in one route variable the final "
        "case dispatches on, so the guards cannot run before the kind is known"
    )
    assert "ssh)" in recipe and "ssm)" in recipe, (
        "the route case must carry both branches: ssh (the SSH engine "
        "forward through devcontainer_config.forwards' ssh form) and ssm "
        "(the EC2 SSM forward)"
    )


def test_connect_recipe_keeps_the_aws_guards_inside_the_ssm_branch_only() -> None:
    """Kind dispatch must not charge an ssh engine the ssm route's requirements.

    The ssh route needs no EC2 id, no region and no profile: an SSH engine
    opens no AWS session. Every guard that exists to ensure the SSM session
    can be opened therefore lives inside the route case's `ssm)` branch
    alone -- textually, after `case "$$route"`, which the run can only
    reach once resolution has exported the kind -- and appears nowhere
    before it, where the ssh route (and the resolution block the ssh route
    shares) could execute it.
    """
    recipe = _connect_recipe_body(_makefile_text())
    kind_at = recipe.index('kind="$$(rd_engine_kind)"')
    route_case_at = recipe.index('case "$$route"')
    ssh_open_at = recipe.index('--name "$$target"')
    ssm_at = recipe.index("ssm)", route_case_at)
    assert kind_at < route_case_at, (
        "the kind must be read before the route case dispatches on it"
    )
    assert route_case_at < ssh_open_at, (
        "the ssh route's forwards open must live inside the route case"
    )
    before_ssm = recipe[:ssm_at]
    ssm_branch = recipe[ssm_at:]
    guards = (
        "REMOTE_AWS_REGION is required",
        "REMOTE_AWS_PROFILE is required",
        "no EC2 instance id is recorded",
        "no instance is selected and no default id is recorded",
    )
    for guard in guards:
        assert guard not in before_ssm, (
            f"the guard {guard!r} runs before the ssm branch, so an ssh engine "
            "(which needs no AWS values at all) would be charged it"
        )
        assert guard in ssm_branch, (
            f"the guard {guard!r} is gone from the ssm branch; the ssm forward still "
            "requires it"
        )
    assert "--instance-id" not in before_ssm, (
        "the ssm route's forwards open must carry the resolved id, and no "
        "earlier line may invoke it"
    )
    assert "DEVCONTAINER_TRANSPORT=ssm" in before_ssm, (
        "the ssh route's conflict refusal must name the guard value that "
        "contradicts an ssh engine, so the remedy is copy-and-pasteable"
    )
    assert "DEVCONTAINER_TRANSPORT=ssh" in before_ssm, (
        "the ec2 route's conflict refusal must name the guard value that "
        "contradicts an EC2 engine, so the remedy is copy-and-pasteable"
    )


def test_connect_start_recipe_rejects_an_unrecognized_transport() -> None:
    """AC-FUNC-002 / AC-TEST-003: an unrecognized DEVCONTAINER_TRANSPORT value
    makes `make connect-start` exit non-zero before any transport starts, printing
    an ERROR line naming the variable, the offending value and the accepted
    values -- proved by actually running the dispatch, not only by inspecting
    the recipe's source text.
    """
    env = dict(os.environ)
    env["DEVCONTAINER_TRANSPORT"] = "bogus-transport"
    result = _run_make(
        "connect-start",
        env=env,
        timeout_env_var=_CONNECT_REJECT_TEST_TIMEOUT_SECONDS_ENV_VAR,
    )
    assert result.returncode != 0, (
        "make connect-start must fail fast on an unrecognized transport"
    )
    assert "ERROR" in result.stderr
    assert "DEVCONTAINER_TRANSPORT" in result.stderr
    assert "bogus-transport" in result.stderr
    for accepted in ("ssh", "ssm", "relay", "iap"):
        assert accepted in result.stderr, (
            f"the accepted-values refusal must name {accepted}, which the dispatch "
            "routes"
        )


def test_connect_recipe_dispatches_the_azure_engine_to_the_relay_route() -> None:
    """The azure kind routes to the relay form, which carries only name and context.

    The relay branch is the one route with no env guards at all: the relay
    address record the deploy wrote IS the config, and the transport reads
    it itself. The azure contradiction refusals name both contradicting
    values symmetrically, the way the ssh refusals do.
    """
    text = _makefile_text()
    recipe = _connect_recipe_body(text)
    assert 'elif [ "$$kind" = "azure" ]; then' in recipe, (
        "the kind dispatch must carry the azure branch"
    )
    assert 'route="relay"' in recipe
    route_case_at = recipe.index('case "$$route"')
    relay_at = recipe.index("relay)", route_case_at)
    relay_branch = recipe[relay_at : recipe.index(";;", relay_at)]
    assert "--name" in relay_branch and "--context" in relay_branch
    for forbidden in (
        "--instance-id",
        "--host",
        "--profile",
        "--region",
        "--docker-addr",
    ):
        assert forbidden not in relay_branch, (
            f"the relay route must never carry {forbidden}: the address record is the "
            "config"
        )
    for guard in ("REMOTE_AWS_REGION is required", "REMOTE_AWS_PROFILE is required"):
        assert guard not in relay_branch, "the relay branch opens no AWS session"
    # The azure contradiction refusals, symmetric with the ssh ones.
    assert "DEVCONTAINER_TRANSPORT=ssm" in recipe and "is an azure engine" in recipe
    assert "DEVCONTAINER_TRANSPORT=ssh" in recipe and "set it to relay" in recipe
    # The mirror guards: relay behind an ssh or an EC2 engine is refused.
    assert "DEVCONTAINER_TRANSPORT=relay selects the azure relay transport" in recipe
    assert "DEVCONTAINER_TRANSPORT=relay needs the engine named" in recipe


def test_connect_recipe_dispatches_the_gcp_engine_to_the_iap_route() -> None:
    """The gcp kind routes to the iap form, whose distinguishing flag is --zone.

    The zone is read through the cli's gcp-zone reader -- the same accessor
    the shell entry points consume -- and the transport reads the rest of
    the engine address record itself, so the route carries the name, the
    zone and the context and nothing else. The gcp contradiction refusals
    name all three other transports symmetrically, the way the ssh and
    azure refusals do.
    """
    text = _makefile_text()
    recipe = _connect_recipe_body(text)
    assert 'elif [ "$$kind" = "gcp" ]; then' in recipe, (
        "the kind dispatch must carry the gcp branch"
    )
    assert 'route="iap"' in recipe
    route_case_at = recipe.index('case "$$route"')
    iap_at = recipe.index("iap)", route_case_at)
    iap_branch = recipe[iap_at : recipe.index(";;", iap_at)]
    assert (
        "--name" in iap_branch and "--context" in iap_branch and "--zone" in iap_branch
    )
    assert "devcontainer_config.cli gcp-zone" in iap_branch, (
        "the zone must come from the record's one cli accessor, never a second read"
    )
    for forbidden in (
        "--instance-id",
        "--host",
        "--profile",
        "--region",
        "--docker-addr",
    ):
        assert forbidden not in iap_branch, (
            f"the iap route must never carry {forbidden}: the address record is the "
            "config"
        )
    for guard in ("REMOTE_AWS_REGION is required", "REMOTE_AWS_PROFILE is required"):
        assert guard not in iap_branch, "the iap branch opens no AWS session"
    # The gcp contradiction refusals, symmetric with the ssh and azure ones.
    for other in ("ssm", "ssh", "relay"):
        assert (
            f"DEVCONTAINER_TRANSPORT={other}" in recipe and "is a gcp engine" in recipe
        )
        assert "set it to iap" in recipe
    # The mirror guards: iap behind an ssh, azure or EC2 engine is refused.
    assert "DEVCONTAINER_TRANSPORT=iap selects the gcp IAP tunnel transport" in recipe
    assert "DEVCONTAINER_TRANSPORT=iap needs the engine named" in recipe
    # The accepted-values refusal names all four transports.
    assert (
        "ssm (the EC2 SSM forward), ssh (the SSH engine forward), relay (the azure "
        "relay forward), and iap (the gcp IAP tunnel forward)" in recipe
    )


def test_shell_env_example_documents_the_transport_selector() -> None:
    """AC-DOC-001 / AC-TEST-002: `shell.env.example`'s `Remote docker engine`
    block names DEVCONTAINER_TRANSPORT, states the ssh default and names both
    accepted values. Any `docs/*.md` path the new commented lines cite must
    itself exist, already contain the string DEVCONTAINER_TRANSPORT -- the
    guard the rejected E6-F2-S1-T3 amendment's dangling
    `docs/environment-files.md` reference did not have -- and must not
    claim the variable "has no effect" or "is not read", the round-2
    doc_review REVIEW_FAIL this file's original version of this guard let
    through: it only checked the variable's name appeared, so it passed
    against a cited section whose prose was stale the moment this task's
    own Makefile change landed a real reader for the variable.
    """
    root = find_root(Path(__file__).resolve().parent)
    shell_env_example_text = _shell_env_example_text()
    block = _remote_docker_engine_block(shell_env_example_text)
    assert "DEVCONTAINER_TRANSPORT" in block
    assert "ssh" in block.lower() and "default" in block.lower()
    assert "ssm" in block.lower()

    cited_doc_paths = set(re.findall(r"\bdocs/[\w./-]+\.md\b", block))
    for doc_path in cited_doc_paths:
        doc_file = root / doc_path
        assert doc_file.is_file(), f"{doc_path!r} is cited but does not exist on disk"
        cited_text = doc_file.read_text(encoding="utf-8")
        assert "DEVCONTAINER_TRANSPORT" in cited_text, (
            f"{doc_path!r} is cited as documenting DEVCONTAINER_TRANSPORT but "
            "does not itself mention the variable"
        )
        lowered_cited_text = cited_text.lower()
        assert "no effect at all" not in lowered_cited_text, (
            f"{doc_path!r} is cited as the DEVCONTAINER_TRANSPORT reference but claims "
            "the variable has 'no effect at all', which this Makefile's connect recipe "
            "contradicts by reading and dispatching on the variable today"
        )
        assert "not read by any code" not in lowered_cited_text, (
            f"{doc_path!r} is cited as the DEVCONTAINER_TRANSPORT reference but claims "
            "the variable is 'not read by any code', which this Makefile's connect "
            "recipe contradicts by reading it today"
        )


# ---------------------------------------------------------------------------
# The instance surface (U2): list-instances and the instance-* targets, the
# complete replacement of `instances` and `record-instance`. The engine is
# `devcontainer_config.instance_ops` behind `devcontainer_config.cli`; the
# contract pinned here is the Makefile half of that split -- every target is
# defined, .PHONY'd and advertised; every INSTANCE-consuming recipe guards an
# empty INSTANCE with usage and exit 2; the ALL=1 targets loop over the
# engine's own discovery instead of a second shell reimplementation of it;
# deploy refuses an accidental replacement unless CONFIRM=replace and
# converges the trust chain from the status JSON's params_present/
# certs_present fields; destroy demands CONFIRM=destroy only when ALL=1 and
# runs the cli's instance-cleanup after Terragrunt's.
# ---------------------------------------------------------------------------


# Every target the U2 surface adds. Defined once so the phony/defined/help-row
# suites cannot list a different set from one another.
INSTANCE_TARGETS: tuple[str, ...] = (
    "list-instances",
    "instance-init",
    "instance-plan",
    "instance-deploy",
    "instance-status",
    "instance-stop",
    "instance-start",
    "instance-destroy",
    "instance-link",
)

# The members of INSTANCE_TARGETS that accept ALL=1 in place of INSTANCE.
INSTANCE_ALL_TARGETS: tuple[str, ...] = (
    "instance-plan",
    "instance-deploy",
    "instance-status",
    "instance-stop",
    "instance-start",
    "instance-destroy",
)

# The cli subcommand each recipe delegates to, pinned together with the
# target so the Makefile stays the thin loop the module docstring of
# `devcontainer_config.instance_ops` describes -- the aws/docker logic lives
# in the engine, never re-implemented inline.
_INSTANCE_TARGET_SUBCOMMANDS: tuple[tuple[str, str | None], ...] = (
    ("list-instances", "instance-list"),
    ("instance-init", "instance-init"),
    ("instance-plan", None),  # Terragrunt-only: init + plan, no cli call
    ("instance-deploy", "instance-link"),
    ("instance-status", "instance-status"),
    ("instance-stop", "instance-stop"),
    ("instance-start", "instance-start"),
    ("instance-destroy", "instance-cleanup"),
    ("instance-link", "instance-link"),
)

# instance-init and instance-link act on exactly one instance by definition:
# "every configured instance" is meaningless for a scaffold or an id record,
# so they take the strict single-instance guard instead of the ALL variant.


def _target_recipe_body(makefile_text: str, target: str) -> str:
    """The recipe lines (tab-indented) that follow `target`'s definition line.

    One generic extractor for the instance surface, the same shape the
    per-target helpers above (`_test_recipe_body`, `_connect_recipe_body`,
    ...) establish; those keep their unit-specific docstrings, this one
    serves the parametrized suites below that read nine targets.
    """
    match = re.search(
        rf"^{re.escape(target)}:[^\n]*\n((?:\t.*\n?)*)", makefile_text, re.MULTILINE
    )
    assert match is not None, f"no {target} target found in Makefile"
    return match.group(1)


def _make_define_body(makefile_text: str, name: str) -> str:
    """The body between `define <name>` and its `endef`, newlines included."""
    match = re.search(
        rf"^define {re.escape(name)}\n(.*?)^endef\s*$",
        makefile_text,
        re.MULTILINE | re.DOTALL,
    )
    assert match is not None, f"no define {name} block found in Makefile"
    return match.group(1)


def _expand_guard_calls(makefile_text: str, recipe: str) -> str:
    """`recipe` with every `$(call GUARD,...)` replaced by the guard's body.

    The usage guards live in `define` blocks shared by every instance target
    (nine near-identical inline copies would be exactly the duplication
    CLAUDE.md forbids), so a test that wants to assert "this recipe checks an
    empty INSTANCE" must resolve the call back to the body the shell actually
    runs. Only `$(1)` is substituted: the guards reference no other argument.
    """

    def replace(match: re.Match[str]) -> str:
        body = _make_define_body(makefile_text, match.group(1))
        return body.replace("$(1)", match.group(2))

    return re.sub(r"\$\(call (\w+),([^)]*)\)", replace, recipe)


def _expanded_instance_recipe(makefile_text: str, target: str) -> str:
    """`_target_recipe_body` with guard calls expanded -- what the shell runs."""
    return _expand_guard_calls(
        makefile_text, _target_recipe_body(makefile_text, target)
    )


@pytest.mark.parametrize("target", INSTANCE_TARGETS)
def test_instance_target_is_phony(target: str) -> None:
    assert target in _phony_targets(_makefile_text())


@pytest.mark.parametrize("target", INSTANCE_TARGETS)
def test_instance_target_is_defined(target: str) -> None:
    assert (
        re.search(rf"^{re.escape(target)}:", _makefile_text(), re.MULTILINE) is not None
    ), f"{target} is .PHONY'd but defines no recipe"


@pytest.mark.parametrize("target", INSTANCE_TARGETS)
def test_instance_target_has_a_help_row(target: str) -> None:
    help_recipe = _help_recipe_body(_makefile_text())
    rows = [line for line in help_recipe.splitlines() if f'"make {target}"' in line]
    assert len(rows) == 1, f"make help must advertise {target} exactly once"


@pytest.mark.parametrize(
    "target",
    [t for t, subcommand in _INSTANCE_TARGET_SUBCOMMANDS if subcommand is not None],
)
def test_instance_recipe_delegates_to_the_cli_subcommand(target: str) -> None:
    """Each recipe shells the cli subcommand of the same concern, never re-implements
    it."""
    makefile_text = _makefile_text()
    recipe = _target_recipe_body(makefile_text, target)
    subcommand = dict(_INSTANCE_TARGET_SUBCOMMANDS)[target]
    assert f"devcontainer_config.cli {subcommand}" in recipe, (
        f"{target} must delegate to `devcontainer_config.cli {subcommand}` "
        "(PYTHONPATH=$(PYTHON_SRC_PATH)), not re-implement it"
    )
    assert "PYTHONPATH=$(PYTHON_SRC_PATH)" in recipe


@pytest.mark.parametrize(
    "target", [t for t in INSTANCE_TARGETS if t != "list-instances"]
)
def test_instance_recipe_guards_a_missing_instance_with_usage_and_exit_two(
    target: str,
) -> None:
    """Usage-on-missing: an INSTANCE-empty run prints usage lines and exits 2."""
    recipe = _expanded_instance_recipe(_makefile_text(), target)
    assert '[ -z "$(INSTANCE)" ]' in recipe, (
        f"{target} never checks INSTANCE for emptiness"
    )
    assert "exit 2" in recipe, f"{target} must exit 2 on a missing INSTANCE"
    assert "make list-instances" in recipe, "the usage lines must point at the listing"


@pytest.mark.parametrize("target", INSTANCE_ALL_TARGETS)
def test_instance_recipe_loops_over_discovery_when_all_is_set(target: str) -> None:
    """ALL=1 iterates the engine's own discovery, one name per loop iteration."""
    recipe = _target_recipe_body(_makefile_text(), target)
    assert "$(DISCOVER_INSTANCE_NAMES)" in recipe, (
        f"{target}'s ALL=1 branch must list instances via $(DISCOVER_INSTANCE_NAMES) "
        "(instances.discover), not a second shell reimplementation of the rule"
    )
    assert "while IFS= read -r name" in recipe, (
        f"{target} must loop one name per iteration"
    )


def test_removed_targets_are_gone_everywhere() -> None:
    """`instances` and `record-instance` have no target, phony entry or help row
    left."""
    makefile_text = _makefile_text()
    phony = _phony_targets(makefile_text)
    for target in ("instances", "record-instance"):
        assert target not in phony
        assert re.search(rf"^{target}:", makefile_text, re.MULTILINE) is None
        assert f'"make {target}"' not in makefile_text
    assert "record-instance.py" not in makefile_text, (
        "the recipe that fed .devcontainer/record-instance.py is deleted, so the "
        "Makefile must not reference the deleted script"
    )


def test_record_instance_script_is_deleted() -> None:
    """The superseded script is gone from disk: the id store lives per instance now."""
    root = find_root(Path(__file__).resolve().parent)
    assert not (root / ".devcontainer" / "record-instance.py").exists(), (
        ".devcontainer/record-instance.py is fully replaced by "
        "devcontainer_config.instance_ops's per-instance id store; delete it"
    )


def test_destroy_requires_confirm_only_in_the_all_branch() -> None:
    """CONFIRM=destroy guards every instance at once, never a named one.

    Asserted against the recipe's textual split at its only `else`: the
    single-instance path (after the else) must not demand a confirmation,
    and the ALL path (before it) must.
    """
    makefile_text = _makefile_text()
    recipe = _target_recipe_body(makefile_text, "instance-destroy")
    assert "CONFIRM" in recipe, "instance-destroy carries no CONFIRM guard at all"
    head, separator, tail = recipe.partition("else \\")
    assert separator, "instance-destroy's ALL/single split is missing"
    assert 'if [ "$(CONFIRM)" != "destroy" ]' in head, (
        "the ALL=1 branch must refuse to run without CONFIRM=destroy"
    )
    assert "CONFIRM" not in tail, (
        "destroying one named instance must not require CONFIRM; only ALL=1 does"
    )


def test_deploy_refuses_replacement_without_confirm_replace() -> None:
    """The plan is read before apply: replacement or destroys refuse without
    CONFIRM=replace."""
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    assert "must be replaced" in recipe, (
        "the guard must match Terraform's replacement wording"
    )
    assert "to destroy" in recipe, (
        "the guard must match the plan summary's destroy count"
    )
    assert 'CONFIRM)" != "replace"' in recipe, (
        "the refusal must be lifted by CONFIRM=replace"
    )
    plan_index = recipe.index("plan_log=")
    apply_index = recipe.index("terragrunt apply")
    assert plan_index < apply_index, (
        "the plan must be captured and guarded before any apply"
    )


def test_deploy_converges_the_trust_chain_from_the_status_json_fields() -> None:
    """certs_present/params_present decide what converge runs; present params skip
    publish."""
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    assert "--json" in recipe, "converge must read instance-status --json"
    for field in ("params_present", "certs_present"):
        assert field in recipe, f"converge must branch on the status JSON's {field}"
    publish_index = recipe.index("cert-publish")
    branch_index = recipe.index('if [ "$$params_present" != "true" ]')
    assert branch_index < publish_index, (
        "publish/install must sit inside the params-absent branch"
    )


def test_destroy_runs_the_cli_cleanup_after_terragrunt_destroy() -> None:
    """The params, context, certs and id die only after Terragrunt's own teardown."""
    recipe = _target_recipe_body(_makefile_text(), "instance-destroy")
    destroy_index = recipe.index("terragrunt destroy -auto-approve")
    cleanup_index = recipe.index("instance-cleanup")
    assert destroy_index < cleanup_index, (
        "instance-cleanup must run after terragrunt destroy, not before or instead of "
        "it"
    )


def test_help_instances_section_carries_the_whole_surface_with_the_naming_rule() -> (
    None
):
    """The INSTANCES section is one section: instance rows, the cert chain, connect,
    remote.

    The moved rows must appear exactly once each -- moved, not copied -- and
    the section header must state the naming rule, that instance names are
    project names.
    """
    makefile_text = _makefile_text()
    help_recipe = _help_recipe_body(makefile_text)
    assert "INSTANCES" in help_recipe
    assert "instance names are project names" in help_recipe
    moved_rows = (
        "make cert-ca",
        "make cert-client",
        "make cert-publish",
        "make cert-install",
        "make cert-status",
        "make push-secrets",
        "make connect-start",
        "make remote",
    )
    for row in moved_rows:
        assert help_recipe.count(f'"{row}"') == 1, (
            f"{row} must appear exactly once in help"
        )


def test_help_instances_section_sits_between_engine_and_build() -> None:
    """Section order: ENGINE, then INSTANCES, then BUILD."""
    help_recipe = _help_recipe_body(_makefile_text())
    engine_index = help_recipe.index("ENGINE")
    instances_index = help_recipe.index('"INSTANCES"')
    build_index = help_recipe.index('"BUILD"')
    assert engine_index < instances_index < build_index


# The instruction-column note rule: every bold legend label and section
# header that carries a note renders through the one `note()` helper, whose
# printf pads the bold name to the instruction column so the note aligns
# with the descriptions below it.


def test_header_notes_render_through_one_helper_at_the_instruction_column() -> None:
    """The note printf appears once, inside `note()`, padded to column 34.

    One printf occurrence proves no header note bypasses the helper; the
    width pin ties the helper's pad to helpline's instruction column, so the
    notes can never drift from the description column the rows use.
    """
    recipe = _help_recipe_body(_makefile_text())
    note_format = "printf '\\n\\033[1m%-34s\\033[0m%s\\n'"
    assert recipe.count(note_format) == 1, (
        "the header-note printf must exist only inside the note() helper"
    )
    assert 'note "Engines"' in recipe
    assert 'note "INSTANCES"' in recipe
    width = re.search(
        re.escape("\\033[1m%-") + r"(\d+)" + re.escape("s\\033[0m%s"), recipe
    )
    assert width is not None, "note() carries no name pad to pin"
    assert int(width.group(1)) == helpline.INSTRUCTION_COLUMN


# The description-column cap (the wrapped help row): every two-column row
# renders through the one `row()` helper defined in the recipe -- rows with
# a description at or under the cap via its printf, longer rows via
# devcontainer_config.helpline -- and the helper's literal constants are
# pinned to the module's geometry so the two renderers cannot drift. The
# legend entries render through `row` too, with an empty target, so their
# names sit in the scope column and their descriptions in the description
# column. The literal fragments below are read out of the recipe text, never
# duplicated as expectations about rendered output.


def test_help_rows_render_through_one_helper() -> None:
    """The two-column printf appears once, inside `row()`, and rows call `row()`.

    One printf occurrence proves no row bypasses the helper (the format lives
    only inside `row()`'s short-row branch); the ENGINE OPTIONS row's `row()`
    call pins that the wrapping-motivating OPTIONS row routes through it too,
    a legend entry's call pins that the legend uses the same columns as the
    table it describes, and the first row's call pins that the helper
    predates every row.
    """
    recipe = _help_recipe_body(_makefile_text())
    row_format = "printf '  \\033[1;36m%-23s\\033[0m %-7s %s\\n'"
    assert recipe.count(row_format) == 1, (
        "the two-column printf must exist only inside the row() helper; a row "
        "rendering through its own printf bypasses the description-column cap"
    )
    assert 'row "ENGINE=local|<name>"' in recipe
    assert 'row "" "both"' in recipe
    assert 'row "make up"' in recipe


def test_help_row_helper_constants_match_the_helpline_module() -> None:
    """`row()`'s literal threshold and column widths equal helpline's geometry.

    The shell helper decides inline-versus-wrapped from its own literals (the
    180-character description cap) and the module wraps from the same
    geometry; reading both sides here is what keeps a change to one from
    silently outdating the other.
    """
    recipe = _help_recipe_body(_makefile_text())
    threshold = re.search(re.escape('"$${#3}" -le ') + r"(\d+)", recipe)
    assert threshold is not None, "row() carries no description-length threshold to pin"
    assert int(threshold.group(1)) == helpline.DESCRIPTION_MAX
    widths = re.search(r"printf '  \\033\[1;36m%-(\d+)s\\033\[0m %-(\d+)s", recipe)
    assert widths is not None, "row() carries no two-column printf to pin"
    assert int(widths.group(1)) == helpline.TARGET_WIDTH
    assert int(widths.group(2)) == helpline.SCOPE_WIDTH


def test_help_column_titles_pin_the_value_columns() -> None:
    """The column titles are flush left, over the columns they name.

    TARGET starts at column 0 -- the section headers' column, per the help
    header's design -- while SCOPE and WHAT IT DOES sit exactly over the
    scope and description columns the rows render at, so the titles govern
    the table all the way down. The prerequisites table's TARGETS /
    REQUIREMENTS titles follow the same rule for its own geometry.
    """
    recipe = _help_recipe_body(_makefile_text())
    titles = re.search(
        r"printf '\\n\\033\[1m%-(\d+)s\\033\[0m %-(\d+)s %s\\n' \"TARGET\" \"SCOPE\"",
        recipe,
    )
    assert titles is not None, "no TARGET/SCOPE column-title row found to pin"
    # TARGET's field spans from column 0 to one separator short of where the
    # scope column begins: the rows' two-space indent plus the target field.
    assert int(titles.group(1)) == 2 + helpline.TARGET_WIDTH
    assert int(titles.group(2)) == helpline.SCOPE_WIDTH
    prerequisite_titles = re.search(
        r"printf '\\033\[1m%-(\d+)s\\033\[0m %s\\n' \"TARGETS\"",
        recipe,
    )
    assert prerequisite_titles is not None, "no TARGETS column-title row found to pin"
    assert int(prerequisite_titles.group(1)) == 2 + helpline.TARGET_WIDTH
    assert "devcontainer_config.helpline" in recipe, (
        "rows past the limit must wrap through devcontainer_config.helpline"
    )


# ---------------------------------------------------------------------------
# Review round: REMOTE_AWS_REGION carries no default anywhere in the
# Makefile, because root.hcl derives each instance's state bucket's name
# from it -- a silently substituted region would address another region's
# bucket instead of failing. The guard macro is the single statement of the
# requirement; every region-consuming target expands it. The deploy recipe
# applies the plan it guarded (saved with -out, removed by a trap), its
# status probes must answer exactly true or false, and the init-bootstrap
# retry triggers only on Terragrunt's own missing-bucket wording.
# ---------------------------------------------------------------------------


# The guard line the REMOTE_AWS_REGION_GUARD define must carry, exactly as
# the Makefile source spells it (the $$ is make's escape for the shell's $).
_REGION_GUARD_LINE = (
    ': "$${REMOTE_AWS_REGION:?REMOTE_AWS_REGION is required and has no default '
    "(root.hcl names each state bucket from it). Set it with: "
    'export REMOTE_AWS_REGION=<region>}"'
)

# The targets that name a region and must therefore expand the guard.
_REGION_GUARD_TARGETS: tuple[str, ...] = (
    "instance-stop",
    "instance-start",
    "instance-destroy",
)


def test_the_makefile_never_defaults_the_region() -> None:
    """No `us-east-1` (and so no `:-us-east-1` fallback) survives anywhere.

    The literal must not appear in any recipe, help row or comment: a
    default that survives in a comment still reads as the sanctioned value,
    and instance-init's REGION= is the AMI/AZ lookup only.
    """
    assert "us-east-1" not in _makefile_text(), (
        "REMOTE_AWS_REGION must have no default in the Makefile: root.hcl "
        "names the state bucket from it, so a fallback region would silently "
        "address the wrong bucket"
    )


def test_the_region_guard_define_carries_the_fail_fast_requirement() -> None:
    body = _make_define_body(_makefile_text(), "REMOTE_AWS_REGION_GUARD")
    assert _REGION_GUARD_LINE in body, (
        "REMOTE_AWS_REGION_GUARD must require the variable with :? and name why there "
        "is no default"
    )


@pytest.mark.parametrize("target", _REGION_GUARD_TARGETS)
def test_region_consuming_targets_expand_the_guard(target: str) -> None:
    """Every region-naming target requires the variable before it runs."""
    recipe = _target_recipe_body(_makefile_text(), target)
    assert "$(REMOTE_AWS_REGION_GUARD)" in recipe, (
        f"{target} names REMOTE_AWS_REGION but never requires it; expand "
        "$(REMOTE_AWS_REGION_GUARD) so an unset region fails fast instead of "
        "falling back"
    )


def test_the_terragrunt_helper_expands_the_region_guard() -> None:
    """tg_init fronts every Terragrunt-running target (plan, deploy,
    destroy), so the guard inside it covers all of them."""
    body = _make_define_body(_makefile_text(), "TERRAGRUNT_INIT_HELPER")
    assert "$(REMOTE_AWS_REGION_GUARD)" in body


def test_instance_init_help_row_presents_region_as_the_ami_az_lookup_only() -> None:
    """REGION= must never read as the deployment region in the help surface.

    instance-init's REGION= resolves the default AMI and the written
    availability zone at scaffold time; the deployment region is
    REMOTE_AWS_REGION. The row must say so -- the description budget the
    three-cloud row shares is tight, so the compression lives in the
    placeholders, never in this scoping statement.
    """
    help_recipe = _help_recipe_body(_makefile_text())
    rows = [line for line in help_recipe.splitlines() if '"make instance-init"' in line]
    assert len(rows) == 1
    assert "REGION=" in rows[0], (
        "the row must still advertise the AMI/AZ lookup variable"
    )
    assert "AMI/AZ" in rows[0], "the row must scope REGION= to the AMI/AZ lookup"
    assert "REMOTE_AWS_REGION" in rows[0], (
        "the row must name the variable that actually selects the deployment region"
    )


def test_instance_init_help_row_names_the_azure_form() -> None:
    """The row must name the azure invocation form alongside the EC2 one.

    The azure form is INSTANCE= with CLOUD=azure and LOCATION= required
    (VM_SIZE= shares the per-cloud default the cli documents); the shared
    INSTANCE= the row carries is the azure form's own selector, so the
    azure-specific tail names the two azure variables the operator must
    choose.
    """
    help_recipe = _help_recipe_body(_makefile_text())
    rows = [line for line in help_recipe.splitlines() if '"make instance-init"' in line]
    assert len(rows) == 1
    assert "CLOUD=azure" in rows[0], "the row must name the azure cloud selector"
    assert "LOCATION=" in rows[0], (
        "the row must name the azure location, the one required azure variable"
    )
    assert "INSTANCE=" in rows[0], "the azure form's selector is the shared INSTANCE="


def test_instance_init_help_row_names_the_gcp_form() -> None:
    """The row must name the gcp invocation form alongside the other two.

    The gcp form is INSTANCE= with CLOUD=gcp, PROJECT= and ZONE= required
    (the region is derived from the zone, so it is never advertised as a
    choice), and the row must name every cloud selector the scaffold
    serves, so an operator scanning for their cloud finds it.
    """
    help_recipe = _help_recipe_body(_makefile_text())
    rows = [line for line in help_recipe.splitlines() if '"make instance-init"' in line]
    assert len(rows) == 1
    assert "CLOUD=gcp" in rows[0], "the row must name the gcp cloud selector"
    assert "PROJECT=" in rows[0], (
        "the row must name the gcp project, a required gcp variable"
    )
    assert "ZONE=" in rows[0], "the row must name the gcp zone, a required gcp variable"
    assert "REGION=" in rows[0] and "AMI/AZ" in rows[0], (
        "the region choice advertised must stay the EC2 AMI/AZ lookup, never a gcp "
        "input"
    )


def test_instance_init_recipe_passes_cloud_location_and_vm_size_when_given() -> None:
    """CLOUD=, LOCATION= and VM_SIZE= ride the same given-only passthrough
    style REGION=/AMI= established: absent variables add no flag at all."""
    recipe = _target_recipe_body(_makefile_text(), "instance-init")
    for variable, flag in (
        ("CLOUD", "--cloud"),
        ("LOCATION", "--location"),
        ("VM_SIZE", "--vm-size"),
        ("REGION", "--region"),
        ("AMI", "--ami"),
    ):
        assert f"$(if $({variable}),{flag} $({variable}),)" in recipe, (
            f"{variable}= must pass through as {flag} only when given"
        )


def test_deploy_applies_the_saved_plan_it_guarded() -> None:
    """The guarded plan is the applied plan: saved with -out, consumed by
    apply, removed on every exit path by the per-instance trap."""
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    plan_out = recipe.index("plan -out=tfplan.deploy")
    apply_index = recipe.index("terragrunt apply -auto-approve tfplan.deploy")
    assert plan_out < apply_index, (
        "apply must consume the saved tfplan.deploy, so the plan that was "
        "guarded is the plan that runs"
    )
    assert "trap 'rm -f \"$$plan_file\"' EXIT" in recipe, (
        "the saved plan file must be removed by the per-instance EXIT trap, "
        "on failure paths too, not left behind in the instance directory"
    )


def test_deploy_status_probes_must_answer_exactly_true_or_false() -> None:
    """Empty, null or malformed probe answers fail the deploy: no `// false`
    fallback and no `|| true` swallowing on the status or jq probes."""
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    assert "// false" not in recipe, (
        "the jq probes must not fall back to false -- an unanswerable probe "
        "would masquerade as 'absent' and skip the trust-chain converge"
    )
    status_index = recipe.index("instance-status")
    line_end = recipe.index("\n", status_index)
    assert "|| true" not in recipe[status_index:line_end], (
        "a failed instance-status probe must fail the deploy, not be swallowed"
    )
    for field in ("certs_present", "params_present"):
        assert f'probe_bool "$$name" {field}' in recipe, (
            f"{field} must be read through the strict probe_bool check"
        )
    assert "true|false)" in recipe, (
        "probe_bool must accept exactly true or false and reject everything else"
    )


def test_init_form_comes_from_one_explicit_probe_not_a_caught_error() -> None:
    """`tg_init` decides the init form before running Terragrunt, from one probe.

    The probe (`devcontainer_config.state_bucket`) composes the backend
    bucket's name from root.hcl's own template, tests the bucket with
    `head-bucket`, and answers `bootstrap` only when the bucket is confirmed
    missing. No error-driven branching may survive: the helper must not
    capture a failed init's log to re-decide from it, must not grep any
    Terragrunt error wording, and must not run init twice -- a failure that
    used to trigger the old catch-and-retry bootstrap now ends the target
    loudly.
    """
    body = _make_define_body(_makefile_text(), "TERRAGRUNT_INIT_HELPER")
    assert "devcontainer_config.state_bucket" in body, (
        "the init form must be decided by devcontainer_config.state_bucket's probe, "
        "not re-derived or guessed in the recipe"
    )
    assert 'if [ "$$init_form" = "bootstrap" ]' in body, (
        "the helper must branch on the probe's answer, not on a caught error"
    )
    assert "--backend-bootstrap" in body, (
        "the bootstrap form must run Terragrunt's own backend bootstrap when the "
        "probe confirms the bucket is missing"
    )
    assert "grep -qi" not in body, (
        "no error wording may be grepped anywhere in the helper: the probe decides, "
        "and a caught init failure must fail the target, never trigger a retry"
    )
    assert "init_log" not in body, (
        "the helper must not capture a failed init's output to re-decide from it -- "
        "that capture was the fallback logic this probe replaced"
    )
    assert body.count("terragrunt init") == 2, (
        "exactly the two init forms (plain and bootstrap) may appear; a retry "
        "would run init again after a failure"
    )


# ---------------------------------------------------------------------------
# The ssh engine lifecycle (feature/ssh-engines, P4): the engine-* targets,
# and the kind refusals every EC2-only target now carries. The predicate and
# the refusal live once in lib.sh (rd_engine_kind / rd_require_engine_kind);
# this file pins that the named recipes route through them, that the new
# targets are defined, .PHONY'd, advertised and delegated like the rest of
# the instance surface, and that the fleet-wide kind guard resolves each
# instance fresh rather than carrying one resolution across a loop.
# ---------------------------------------------------------------------------


ENGINE_TARGETS: tuple[str, ...] = ("engine-init", "engine-verify", "engine-remove")

# The EC2-only targets whose own recipe must carry the per-instance kind
# refusal (cert-ca/cert-client/cert-publish route through certs.sh, covered
# separately below; bucket-list and cert-status are fleet-wide and carry the
# fleet guard; cert-install's refusal sits ahead of its readiness poll).
EC2_ONLY_RECIPE_TARGETS: tuple[str, ...] = (
    "instance-plan",
    "instance-deploy",
    "instance-stop",
    "instance-start",
    "instance-destroy",
    "instance-link",
)

_LIB_SH_RELATIVE = Path(".devcontainer") / "remote-docker" / "lib.sh"
_CERTS_SH_RELATIVE = Path(".devcontainer") / "remote-docker" / "certs.sh"


def _lib_sh_text() -> str:
    root = find_root(Path(__file__).resolve().parent)
    return (root / _LIB_SH_RELATIVE).read_text(encoding="utf-8")


def _certs_sh_text() -> str:
    root = find_root(Path(__file__).resolve().parent)
    return (root / _CERTS_SH_RELATIVE).read_text(encoding="utf-8")


@pytest.mark.parametrize("target", ENGINE_TARGETS)
def test_engine_target_is_phony(target: str) -> None:
    assert target in _phony_targets(_makefile_text())


@pytest.mark.parametrize("target", ENGINE_TARGETS)
def test_engine_target_is_defined(target: str) -> None:
    assert (
        re.search(rf"^{re.escape(target)}:", _makefile_text(), re.MULTILINE) is not None
    ), f"{target} is .PHONY'd but defines no recipe"


@pytest.mark.parametrize("target", ENGINE_TARGETS)
def test_engine_target_has_a_help_row(target: str) -> None:
    help_recipe = _help_recipe_body(_makefile_text())
    rows = [line for line in help_recipe.splitlines() if f'"make {target}"' in line]
    assert len(rows) == 1, f"make help must advertise {target} exactly once"


@pytest.mark.parametrize("target", ENGINE_TARGETS)
def test_engine_recipe_guards_a_missing_instance_with_usage_and_exit_two(
    target: str,
) -> None:
    """The same single-instance usage guard the instance targets apply."""
    recipe = _expanded_instance_recipe(_makefile_text(), target)
    assert '[ -z "$(INSTANCE)" ]' in recipe, (
        f"{target} never checks INSTANCE for emptiness"
    )
    assert "exit 2" in recipe, f"{target} must exit 2 on a missing INSTANCE"
    assert "make list-instances" in recipe, "the usage lines must point at the listing"


@pytest.mark.parametrize(
    ("target", "delegate"),
    (
        ("engine-init", "devcontainer_config.cli engine-init"),
        ("engine-verify", "devcontainer_config.transport_ssh verify"),
        ("engine-remove", "devcontainer_config.cli engine-remove"),
    ),
)
def test_engine_recipe_delegates_to_the_engine_of_the_same_concern(
    target: str, delegate: str
) -> None:
    """The recipe resolves and kind-checks; the operation lives in its engine."""
    recipe = _target_recipe_body(_makefile_text(), target)
    assert delegate in recipe, (
        f"{target} must delegate to `{delegate}` "
        "(PYTHONPATH=$(PYTHON_SRC_PATH)), not re-implement it"
    )
    assert "PYTHONPATH=$(PYTHON_SRC_PATH)" in recipe


def test_engine_init_recipe_guards_host_and_user() -> None:
    """HOST and USER are the manifest's required fields; the recipe refuses
    their absence with usage and exit 2, before the cli ever runs."""
    recipe = _target_recipe_body(_makefile_text(), "engine-init")
    assert '[ -z "$(HOST)" ]' in recipe
    assert '[ -z "$(USER)" ]' in recipe
    assert "exit 2" in recipe


def test_engine_init_recipe_states_the_platform_guidance() -> None:
    """The one-liner the help row and the refusal both owe the operator:
    Linux engines default to the socket; a Windows engine needs the tcp
    destination, because Windows OpenSSH cannot forward to one."""
    recipe = _target_recipe_body(_makefile_text(), "engine-init")
    assert "tcp://localhost:2375" in recipe


def test_engine_remove_recipe_demands_confirm_remove() -> None:
    """The exact-command refusal style bucket-delete and clean ALL=1 apply."""
    recipe = _target_recipe_body(_makefile_text(), "engine-remove")
    assert '[ "$(CONFIRM)" != "remove" ]' in recipe
    assert "make engine-remove INSTANCE=<name> CONFIRM=remove" in recipe


def test_engine_remove_without_confirm_refuses_before_anything_resolves() -> None:
    """Proved live: the refusal fires before the resolver runs, so nothing
    is touched and no resolution diagnosis can preempt the confirm demand."""
    root = find_root(Path(__file__).resolve().parent)
    make_path = shutil.which("make")
    assert make_path is not None, (
        "make must be installed on the machine running this suite"
    )
    environment = dict(os.environ)
    for inherited in ("MAKEFLAGS", "MAKELEVEL", "MFLAGS"):
        environment.pop(inherited, None)
    result = subprocess.run(
        [make_path, "engine-remove", "INSTANCE=no-such-engine-here"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_GUARD_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "CONFIRM=remove" in combined
    assert "Could not resolve" not in combined, (
        "the confirm refusal must fire before the resolver, whose diagnosis "
        "would otherwise answer for an unconfirmed destructive run"
    )


def test_engine_and_all_refuses_on_a_resolver_loop_target() -> None:
    """Proved live: ENGINE pins exactly one engine and ALL=1 enumerates every
    configured instance, so a resolver-loop target refuses the combination
    before any discovery or resolution runs, naming both selections."""
    root = find_root(Path(__file__).resolve().parent)
    make_path = shutil.which("make")
    assert make_path is not None, (
        "make must be installed on the machine running this suite"
    )
    environment = dict(os.environ)
    environment["ENGINE"] = "local"
    for inherited in ("MAKEFLAGS", "MAKELEVEL", "MFLAGS"):
        environment.pop(inherited, None)
    result = subprocess.run(
        [make_path, "instance-status", "ALL=1"],
        cwd=root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_GUARD_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert result.returncode != 0
    combined = result.stdout + result.stderr
    assert "ENGINE=local" in combined, (
        "the refusal must name the ENGINE value it refuses"
    )
    assert "ALL=1" in combined, "the refusal must name the fleet form it refuses"
    assert "Could not resolve" not in combined, (
        "the refusal must fire before the resolver, whose diagnosis would "
        "otherwise answer for a run the caller did not ask for"
    )


@pytest.mark.parametrize(
    ("target", "ec2_remedy"),
    (
        ("engine-init", None),
        ("engine-verify", "make connect-start"),
        ("engine-remove", "make instance-destroy"),
    ),
)
def test_engine_recipe_carries_the_kind_refusal(
    target: str, ec2_remedy: str | None
) -> None:
    """engine-verify is the ssh-only check and engine-remove removes ssh
    engines only; both refuse the other kind through the one lib.sh refusal,
    naming the EC2 analog as the remedy. engine-init has no kind guard: it
    scaffolds a manifest and refuses nothing about existing kinds."""
    recipe = _target_recipe_body(_makefile_text(), target)
    if ec2_remedy is None:
        assert "rd_require_engine_kind" not in recipe
        return
    assert "rd_require_engine_kind ssh" in recipe
    assert ec2_remedy in recipe, f"{target}'s refusal must name the EC2 remedy"


@pytest.mark.parametrize("target", EC2_ONLY_RECIPE_TARGETS)
def test_ec2_only_recipe_carries_the_per_instance_kind_refusal(target: str) -> None:
    recipe = _target_recipe_body(_makefile_text(), target)
    assert 'rd_require_engine_kind ec2 "$(EC2_KIND_REMEDY)"' in recipe, (
        f"{target} reaches EC2 state only and must refuse an ssh engine "
        "through rd_require_engine_kind, naming the engine-* remedy"
    )


def test_the_kind_refusals_loop_re_resolution_not_one_carried_kind() -> None:
    """ALL=1 loops resolve each instance fresh: KIND is exported by
    resolution, so a loop that skipped re-resolution would kind-check every
    iteration against the first instance's kind."""
    makefile_text = _makefile_text()
    for target in (
        "instance-plan",
        "instance-deploy",
        "instance-stop",
        "instance-start",
        "instance-destroy",
    ):
        recipe = _target_recipe_body(makefile_text, target)
        assert "unset RD_INSTANCE_RESOLVED" in recipe, (
            f"{target}'s loop must clear the resolver's once-per-process guard "
            "so every iteration resolves its own instance and its own kind"
        )


def test_the_state_fleet_guard_resolves_every_instance_and_refuses_mixed() -> None:
    """The state surfaces are per kind, so the guard resolves each instance
    fresh (never one carried kind), refuses a fleet that mixes kinds, and
    answers with the single kind the fleet carries in fleet_kind for the
    caller to dispatch on."""
    body = _make_define_body(_makefile_text(), "FLEET_STATE_KIND_GUARD")
    assert "$(DISCOVER_INSTANCE_NAMES)" in body, (
        "the guard enumerates through the engine's own discovery, never a "
        "second shell reimplementation"
    )
    assert "unset RD_INSTANCE_RESOLVED" in body
    assert 'fleet_kind="$$1"' in body, (
        "the guard must answer with the fleet's one kind for the caller's dispatch"
    )
    assert 'fleet_kind="ec2"' in body, (
        "an empty fleet reads as the EC2 kind the surfaces have always served"
    )
    assert "mixes engine kinds" in body, (
        "a fleet carrying both remote kinds is refused, naming them, never skipped"
    )
    assert "$(1)" in body, "an all-ssh fleet is refused with the family's own remedy"


@pytest.mark.parametrize(
    ("target", "remedy_variable"),
    (
        ("bucket-list", "BUCKET_KIND_REMEDY"),
        ("bucket-delete", "BUCKET_KIND_REMEDY"),
    ),
)
def test_fleet_wide_state_target_expands_the_fleet_state_guard(
    target: str, remedy_variable: str
) -> None:
    """bucket-list and bucket-delete address no single instance, so their kind
    decision is the fleet state guard with the BUCKET_KIND_REMEDY remedy; the
    recipe then dispatches on the fleet's kind between the s3 and azure
    surfaces."""
    recipe = _target_recipe_body(_makefile_text(), target)
    assert f"$(call FLEET_STATE_KIND_GUARD,$({remedy_variable}))" in recipe, (
        f"{target} addresses no single instance, so its kind refusal is the "
        f"fleet guard with the {remedy_variable} remedy"
    )
    assert "fleet_kind" in recipe, f"{target} must dispatch on the fleet's kind"
    assert "devcontainer_config.state_store" in recipe, (
        f"{target} must reach the azure fleet's storage accounts through the state "
        "store"
    )
    assert "devcontainer_config.state_bucket" in recipe, (
        f"{target} must keep the EC2 fleet's bucket surface"
    )


def test_bucket_delete_single_instance_arm_keeps_the_predicate_refusal() -> None:
    """The non-ALL arm resolves one named instance and refuses an ssh engine
    through the one predicate, naming the bucket remedy.

    The ALL=1 arm's fleet guard is pinned above; this is the other half of
    the same per-kind contract, and it rides the shared predicate rather
    than a second refusal. The refusal sits inside the resolver's kind
    check's else branch, after the azure arm, exactly as the other
    single-instance EC2 arms place theirs.
    """
    recipe = _target_recipe_body(_makefile_text(), "bucket-delete")
    assert recipe.count('rd_require_engine_kind ec2 "$(BUCKET_KIND_REMEDY)"') == 1, (
        "the single-instance EC2 refusal must appear exactly once, in the non-ALL arm"
    )
    resolve_at = recipe.index("rd_resolve_instance")
    azure_at = recipe.index('if [ "$$(rd_engine_kind)" = "azure" ]; then', resolve_at)
    else_at = recipe.index("else", azure_at)
    refusal_at = recipe.index('rd_require_engine_kind ec2 "$(BUCKET_KIND_REMEDY)"')
    assert azure_at < else_at < refusal_at, (
        "bucket-delete's single-instance EC2 arm must keep the "
        "rd_require_engine_kind refusal naming the BUCKET_KIND_REMEDY, inside "
        "the resolve's kind check's else branch"
    )


def test_cert_status_refuses_only_ssh_engines_fleet_wide() -> None:
    """cert-status renders all three remote kinds' local TLS material (EC2,
    azure and gcp all carry a client certificate and a CA), so instead of the
    mixed-refusing fleet guard it loops the fleet refusing only an ssh engine
    through the one predicate, naming the cert remedy."""
    recipe = _target_recipe_body(_makefile_text(), "cert-status")
    assert "$(DISCOVER_INSTANCE_NAMES)" in recipe
    assert "unset RD_INSTANCE_RESOLVED" in recipe
    assert 'case "$$(rd_engine_kind)" in ec2|azure|gcp)' in recipe
    assert 'rd_require_engine_kind ec2 "$(CERT_KIND_REMEDY)"' in recipe
    assert "devcontainer_config.certs status" in recipe
    assert "FLEET_STATE_KIND_GUARD" not in recipe, (
        "cert-status deliberately reports a fleet mixing the remote kinds, "
        "so the mixed-refusing state guard must not front it"
    )


def test_cert_install_dispatches_by_kind_before_its_readiness_poll() -> None:
    """The poll reads an EC2 id (azure) or waits on the record's VM (azure);
    an ssh engine must be refused before either poll can mistake its own
    precondition for a poll failure, and the kind is read once, before any
    poll runs."""
    recipe = _target_recipe_body(_makefile_text(), "cert-install")
    kind_at = recipe.index('kind="$$(rd_engine_kind)"')
    refusal_at = recipe.index('rd_require_engine_kind ec2 "$(CERT_KIND_REMEDY)"')
    poll_at = recipe.index("instance-status")
    wait_agent_at = recipe.index("azure-wait-agent")
    install_at = recipe.index("$(CERTS_SH) install")
    assert kind_at < poll_at, "the kind must be read before either poll runs"
    assert kind_at < wait_agent_at
    assert refusal_at > wait_agent_at, (
        "the ssh refusal sits in the dispatch's else branch, after the remote "
        "kinds' polls, and never charges them"
    )
    assert wait_agent_at < install_at, (
        "the azure readiness poll must precede the install arm, which drives the VM"
    )
    assert install_at < recipe.index(
        '> "$$HOME/.docker/certs/$(INSTANCE)/installed"'
    ), (
        "the installed marker is WRITTEN after the install arm ran, for "
        "converge; the gcp arm's compare-on-rerun reads it earlier, which "
        "is the drift check doing its job"
    )


def test_cert_install_azure_branch_polls_through_the_shared_cli_surface() -> None:
    """The azure readiness poll rides the cli's azure-wait-agent, which wraps
    transport_azure.wait_agent_ready -- the one home of the poll."""
    recipe = _target_recipe_body(_makefile_text(), "cert-install")
    assert "devcontainer_config.cli azure-wait-agent" in recipe


def test_the_cert_issuing_script_refuses_ssh_engines_once_for_all_four() -> None:
    """cert-ca, cert-client, cert-publish and cert-install all route through
    certs.sh, so the ssh refusal lives at its single resolve point, after
    it. The refusal is ssh-only: an azure engine keeps all four subcommands,
    publishing into its own Key Vault and installing through the azure
    transport, so a whole-kind ec2 guard would strand it."""
    text = _certs_sh_text()
    resolve_at = text.index("rd_resolve_instance")
    guard_at = text.index('if [ "$(rd_engine_kind)" = "ssh" ]; then')
    assert resolve_at < guard_at
    assert "no TLS material exists for ssh engines" in text


def test_lib_sh_carries_the_centralized_kind_predicate() -> None:
    text = _lib_sh_text()
    assert "rd_engine_kind()" in text
    assert "printf '%s\\n' \"${KIND:-ec2}\"" in text
    assert "rd_require_engine_kind()" in text


def test_lib_sh_reads_the_kind_only_through_the_predicate() -> None:
    """The P3-era `${KIND:-...}` reads are gone from lib.sh: the predicate is
    the one site the variable is read at."""
    text = _lib_sh_text()
    assert text.count('"${KIND:-') == 1, (
        "rd_engine_kind must be the only lib.sh site reading KIND; every "
        "other kind-aware branch reads it through the predicate"
    )


def test_the_ec2_kind_remedy_names_the_engine_surface() -> None:
    makefile_text = _makefile_text()
    remedy = _make_variable(makefile_text, "EC2_KIND_REMEDY")
    assert "engine-verify" in remedy
    assert "engine-remove" in remedy
    assert "connect-start" in remedy
    assert "," not in remedy, (
        "the remedy rides a $(call ...) argument, which splits on commas"
    )


# ---------------------------------------------------------------------------
# The azure instance lifecycle (feat/azure-relay-engine, slice 4): the
# instance-* targets widen from EC2-only to ec2|azure, the init helper
# dispatches on the engine kind, and the deploy writes the azure engine's
# address record from the terragrunt outputs. The EC2 bodies stay pinned
# where the branches separate; these pins hold the azure side of each split.
# ---------------------------------------------------------------------------


def test_the_init_helper_dispatches_by_engine_kind() -> None:
    """tg_init serves both Terragrunt-running kinds: azure ensures its state
    store through state_store (Terragrunt's azurerm backend has no
    --backend-bootstrap form), and the EC2 branch keeps the exact
    probe-then-init flow, region guard included."""
    body = _make_define_body(_makefile_text(), "TERRAGRUNT_INIT_HELPER")
    assert "instances.read_kind" in body, (
        "the kind comes from the engine's own discriminator"
    )
    assert "devcontainer_config.state_store ensure" in body
    assert "devcontainer_config.state_bucket init-form" in body
    branch_at = body.index('if [ "$$kind" = "azure" ]; then')
    azure_at = body.index("state_store ensure", branch_at)
    else_at = body.index("else", azure_at)
    guard_at = body.index("$(REMOTE_AWS_REGION_GUARD)", else_at)
    ec2_at = body.index("devcontainer_config.state_bucket init-form", guard_at)
    assert azure_at < else_at < guard_at < ec2_at, (
        "the azure branch must carry no region guard; the EC2 branch keeps it "
        "ahead of its init-form probe"
    )


@pytest.mark.parametrize(
    "target",
    (
        "instance-plan",
        "instance-deploy",
        "instance-stop",
        "instance-start",
        "instance-destroy",
    ),
)
def test_widened_target_allows_the_three_remote_kinds_and_refuses_only_ssh(
    target: str,
) -> None:
    """The widened targets resolve, read the kind once, and refuse only the
    ssh kind through the one predicate; the EC2 remedy stays the refusal's
    remedy line, and all three remote kinds pass the kind check."""
    recipe = _target_recipe_body(_makefile_text(), target)
    assert 'case "$$kind" in ec2|azure|gcp)' in recipe, (
        f"{target} must allow all three remote kinds through its kind check"
    )
    assert 'rd_require_engine_kind ec2 "$(EC2_KIND_REMEDY)"' in recipe, (
        f"{target}'s ssh refusal must still ride the EC2 remedy"
    )


@pytest.mark.parametrize("target", ("instance-stop", "instance-start"))
def test_power_targets_keep_the_region_on_the_ec2_branch_only(target: str) -> None:
    """The azure and gcp arms need no region flag and no region guard; the
    EC2 arm keeps both, byte-identical inside its branch."""
    recipe = _target_recipe_body(_makefile_text(), target)
    ec2_at = recipe.index('if [ "$$kind" = "ec2" ]; then')
    else_at = recipe.index("else", ec2_at)
    fi_at = recipe.index("fi;", else_at)
    ec2_branch = recipe[ec2_at:else_at]
    other_branch = recipe[else_at:fi_at]
    assert "--region" in ec2_branch, "the EC2 arm keeps its --region flag"
    assert "$(REMOTE_AWS_REGION_GUARD)" in ec2_branch, (
        "the region guard moved into the EC2 branch, where the region is required"
    )
    assert "--region" not in other_branch, "the azure and gcp arms carry no region flag"
    assert "$(REMOTE_AWS_REGION_GUARD)" not in other_branch
    assert 'if [ "$$kind" = "azure" ]' not in recipe, (
        "the dispatch is EC2-versus-the-rest: every non-EC2 kind runs the same "
        "region-less cli invocation"
    )


def test_deploy_writes_the_azure_address_record_from_the_outputs() -> None:
    """After apply, the azure branch reads `terragrunt output -json` and
    writes the engine-address record through
    instances.write_engine_address, failing fast naming any missing required
    output; the EC2 branch keeps the instance-link flow."""
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    assert "instances.write_engine_address" in recipe
    for required in (
        "vm_name",
        "vm_resource_id",
        "resource_group",
        "relay_namespace",
        "hybrid_connection",
        "vault_name",
        "vault_uri",
        "location",
    ):
        assert f"'{required}'" in recipe, (
            f"the record writer must require the {required} output, failing fast "
            "naming it"
        )
    assert "terragrunt output -json" in recipe
    apply_at = recipe.index("terragrunt apply -auto-approve tfplan.deploy")
    record_at = recipe.index("instances.write_engine_address")
    link_at = recipe.index("devcontainer_config.cli instance-link")
    assert apply_at < record_at < link_at or apply_at < link_at < record_at, (
        "both addressing steps run after the apply they derive from"
    )


def test_destroy_azure_branch_runs_without_the_region_or_the_init_helper() -> None:
    """The azure destroy arm needs no region guard and no tg_init (the azurerm
    backend bootstraps nothing); it still cds into the instance directory for
    the terragrunt destroy, and the cli cleanup runs without --region."""
    recipe = _target_recipe_body(_makefile_text(), "instance-destroy")
    azure_at = recipe.index(
        'if [ "$$kind" = "azure" ]; then', recipe.index("[DESTROY]")
    )
    gcp_at = recipe.index('elif [ "$$kind" = "gcp" ]; then', azure_at)
    else_at = recipe.index("else", gcp_at)
    azure_branch = recipe[azure_at:gcp_at]
    ec2_branch = recipe[else_at : recipe.index("fi;", else_at)]
    assert "remote-instances/$$name" in azure_branch, (
        "the azure arm cds into the instance directory itself, tg_init does not run "
        "for it"
    )
    assert "tg_init" not in azure_branch
    assert "$(REMOTE_AWS_REGION_GUARD)" not in azure_branch
    assert "$(REMOTE_AWS_REGION_GUARD)" in ec2_branch
    assert "tg_init" in ec2_branch
    assert "--region" not in azure_branch
    assert "--region" in ec2_branch


def test_destroy_gcp_branch_keeps_the_init_helper_without_the_region() -> None:
    """The gcp destroy arm keeps the tg_init (the gcs backend must reach its
    bucket to read the state a destroy needs, and the ensure makes it exist)
    and carries no region guard: the record's zone and project address the
    VM, and the cli cleanup runs without --region."""
    recipe = _target_recipe_body(_makefile_text(), "instance-destroy")
    assert "the gcp VM and its disks are deleted" in recipe
    assert "its five secrets are deleted by cleanup" in recipe
    # The destroy dispatch is the second gcp branch in the recipe; the first
    # is the note block above it.
    note_end = recipe.index(
        "fi;", recipe.index("its five secrets are deleted by cleanup")
    )
    gcp_at = recipe.index('elif [ "$$kind" = "gcp" ]; then', note_end)
    else_at = recipe.index("else", gcp_at)
    gcp_branch = recipe[gcp_at:else_at]
    assert "tg_init" in gcp_branch, (
        "the ensure runs before a destroy, like the EC2 arm's"
    )
    assert "$(REMOTE_AWS_REGION_GUARD)" not in gcp_branch
    assert "--region" not in gcp_branch
    assert "terragrunt destroy -auto-approve" in gcp_branch
    assert "instance-cleanup" in gcp_branch


def test_destroy_azure_note_names_the_vm_and_its_disks() -> None:
    recipe = _target_recipe_body(_makefile_text(), "instance-destroy")
    assert "the azure VM and its disks are deleted" in recipe
    assert "the EC2 instance and its volumes are deleted" in recipe


def test_instance_link_refuses_azure_naming_the_deploy_remedy() -> None:
    """instance-link stays EC2-only; an azure engine is refused naming the
    deploy that writes its record as the re-link path."""
    recipe = _target_recipe_body(_makefile_text(), "instance-link")
    azure_at = recipe.index("azure)")
    branch = recipe[azure_at : recipe.index("esac", azure_at)]
    assert "there is no EC2 id to link" in branch
    assert "make instance-deploy INSTANCE=" in branch
    assert 'rd_require_engine_kind ec2 "$(EC2_KIND_REMEDY)"' in recipe, (
        "the ssh kind still rides the shared EC2 remedy"
    )


def test_a_failed_plan_prints_its_output_and_names_the_force_unlock_remedy() -> None:
    """A killed deploy's stale lock is actionable, not discarded.

    A deploy killed mid-plan leaves the state backend's lock in place, and
    the next plan dies acquiring it -- under the captured assignment the
    output naming `Error acquiring the state lock` and the lease id used to
    be thrown away with the failing subshell. The recipe now prints the
    captured output to stderr and names `terragrunt force-unlock <lock-id>`
    run from the instance directory, reading the id from that output; the
    azure arm's `terragrunt output -json` capture gets the same treatment.
    The success path is untouched: the outcome-summary guard still greps
    the same plan_log after a successful plan.
    """
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    plan_at = recipe.index("plan_log=$$(terragrunt plan -out=tfplan.deploy 2>&1) || {")
    print_at = recipe.index("printf '%s\\n' \"$$plan_log\" >&2", plan_at)
    remedy_at = recipe.index("terragrunt force-unlock <lock-id>", plan_at)
    directory_at = recipe.index("cd remote-instances/%s", plan_at)
    assert print_at < directory_at < remedy_at, (
        "the plan-failure arm must print the captured output and name "
        "terragrunt force-unlock <lock-id> run from the instance directory"
    )
    assert (
        "printf '%s\\n' \"$$plan_log\" | grep -qE 'No changes\\.|To perform exactly "
        "these actions'" in recipe
    ), "the success path's outcome-summary guard must survive unchanged"
    output_at = recipe.index("outputs_json=$$(terragrunt output -json) || {")
    output_print_at = recipe.index("printf '%s\\n' \"$$outputs_json\" >&2", output_at)
    output_remedy_at = recipe.index("terragrunt force-unlock <lock-id>", output_at)
    assert output_print_at < output_remedy_at, (
        "the azure arm's failed output capture must print what it captured "
        "before naming the same force-unlock remedy"
    )


def test_deploy_gate_reinstalls_onto_a_replaced_azure_vm() -> None:
    """The installed marker, once present, must name the VM that is running.

    CONFIRM=replace replaces the VM while the vault secrets and the marker
    survive, so a marker's bare presence no longer proves the daemon
    material exists anywhere: the fresh VM has none. On azure the gate
    reads the engine address record's vm_resource_id and reinstalls when
    the marker's recorded id differs from the record; on EC2 the gate
    keeps the marker's bare presence, because an EC2 marker carries no
    resource id.
    """
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    assert 'marker="$$HOME/.docker/certs/$$name/installed"' in recipe, (
        "the converge gate must read the installed marker through the named "
        "path, so the recorded-id comparison and the presence check test the "
        "same file"
    )
    assert (
        'if [ "$$params_present" != "true" ] || [ ! -f "$$marker" ]; '
        "then install_needed=1; fi;" in recipe
    ), "the marker-absent half of the gate keeps the condition it always had"
    azure_gate_at = recipe.index(
        '[ "$$install_needed" = "0" ] && [ "$$kind" = "azure" ]'
    )
    record_at = recipe.index("instances.engine_address", azure_gate_at)
    compare_at = recipe.index(
        '[ "$$(cat "$$marker")" = "$$recorded_vm" ] || install_needed=1'
    )
    assert azure_gate_at < record_at < compare_at, (
        "the recorded-id comparison must sit inside the azure branch alone, "
        "reading the engine address record before comparing the marker against it"
    )


def test_cert_install_marker_carries_the_vm_resource_id_on_azure_only() -> None:
    """On azure the marker records the VM the material was installed on;
    on EC2 it stays the bare marker the converge has always checked."""
    recipe = _target_recipe_body(_makefile_text(), "cert-install")
    install_at = recipe.index("$(CERTS_SH) install")
    marker_if_at = recipe.index('if [ "$$kind" = "azure" ]; then', install_at)
    else_at = recipe.index("else", marker_if_at)
    azure_arm = recipe[marker_if_at:else_at]
    ec2_arm = recipe[else_at : recipe.index("fi", else_at)]
    assert "instances.engine_address" in azure_arm, (
        "the azure arm must read the engine address record, the same accessor "
        "style the deploy recipe writes it with"
    )
    assert "vm_resource_id" in azure_arm, (
        "the azure marker must record the record's vm_resource_id, so converge "
        "can tell an install performed on a replaced-away VM from one performed "
        "on the VM now running"
    )
    assert 'touch "$$HOME/.docker/certs/$(INSTANCE)/installed"' in ec2_arm, (
        "the EC2 arm keeps the bare marker it has always written"
    )
    assert "instances.engine_address" not in ec2_arm, (
        "the recorded-id write is the azure arm's alone: EC2 has no resource "
        "id for the marker to carry"
    )


# ---------------------------------------------------------------------------
# The gcp engine kind's lifecycle, state-store and certificate wiring.
# ---------------------------------------------------------------------------


def test_tg_init_gcp_arm_ensures_the_gcp_state_store() -> None:
    """The gcp kind's init work is state_store_gcp's ensure -- Terragrunt's
    gcs backend bootstraps nothing -- and carries no region guard, the same
    shape the azure arm keeps."""
    helper = _make_define_body(_makefile_text(), "TERRAGRUNT_INIT_HELPER")
    azure_at = helper.index('if [ "$$kind" = "azure" ]; then')
    gcp_at = helper.index('elif [ "$$kind" = "gcp" ]; then', azure_at)
    else_at = helper.index("else", gcp_at)
    gcp_arm = helper[gcp_at:else_at]
    ec2_arm = helper[else_at : helper.index("fi;", else_at)]
    assert "devcontainer_config.state_store_gcp ensure" in gcp_arm
    assert "terragrunt" not in gcp_arm, "the gcp ensure replaces bootstrap outright"
    assert "$(REMOTE_AWS_REGION_GUARD)" not in gcp_arm, (
        "the record's region addresses the bucket; no region is required"
    )
    assert "$(REMOTE_AWS_REGION_GUARD)" in ec2_arm, "the EC2 arm keeps its region guard"
    assert "state_bucket init-form" in ec2_arm, (
        "the EC2 arm keeps its probe-decided form"
    )
    assert "devcontainer_config.state_store ensure" in helper[azure_at:gcp_at], (
        "the azure arm keeps its own ensure"
    )


def test_deploy_gcp_writes_the_address_record_from_the_outputs() -> None:
    """After apply, the gcp branch reads `terragrunt output -json` and writes
    the engine-address record through instances.write_engine_address, failing
    fast naming any missing required output; the azure and EC2 branches keep
    their own flows."""
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    gcp_at = recipe.index(
        'elif [ "$$kind" = "gcp" ]; then', recipe.index("terragrunt apply")
    )
    # The arm boundary is the EC2 branch's instance-link step: slicing to the
    # next "else" would stop inside the record-writer's own python one-liner,
    # whose conditional expressions carry the word too.
    else_at = recipe.index("devcontainer_config.cli instance-link", gcp_at)
    gcp_arm = recipe[gcp_at:else_at]
    assert "instances.write_engine_address" in gcp_arm
    assert "terragrunt output -json" in gcp_arm
    for required in (
        "instance_name",
        "zone",
        "project_id",
        "region",
        "secrets_prefix",
        "state_bucket",
    ):
        assert f"'{required}'" in gcp_arm, (
            f"the gcp record writer must require the {required} output, failing fast "
            "naming it"
        )
    assert "missing required terragrunt outputs" in gcp_arm
    # The azure record's required keys stay untouched.
    for azure_required in ("vm_resource_id", "relay_namespace", "vault_uri"):
        assert f"'{azure_required}'" in recipe
    apply_at = recipe.index("terragrunt apply -auto-approve tfplan.deploy")
    gcp_record_at = recipe.index("instances.write_engine_address", gcp_at)
    assert apply_at < gcp_record_at, (
        "the gcp record is written after the apply it derives from"
    )


def test_deploy_gcp_installed_marker_names_the_vm() -> None:
    """The installed marker names the VM the material was applied to, so a
    gcp instance replaced under CONFIRM=replace reinstalls.

    The marker carries the VM's NUMERIC id (what cert-install's gcp arm
    writes), and the gate compares it against the live VM's numeric id read
    off the same describe -- the record carries no id, so the describe is
    where the azure arm's vm_resource_id comes from on this kind.
    """
    recipe = _target_recipe_body(_makefile_text(), "instance-deploy")
    gcp_gate_at = recipe.index('[ "$$install_needed" = "0" ] && [ "$$kind" = "gcp" ]')
    gate = recipe[gcp_gate_at : recipe.index("fi;", gcp_gate_at)]
    assert "instances.engine_address" in gate, (
        "the gcp gate reads the record for the VM name, zone and project the describe "
        "needs"
    )
    assert '--format="value(id)"' in gate, (
        "the gate compares the marker against the live VM's numeric id, the "
        "value cert-install's gcp arm writes into the marker"
    )
    assert '[ "$$(cat "$$marker")" = "$$recorded_vm" ] || install_needed=1;' in gate, (
        "the azure arm's comparison shape carries over: marker vs live id"
    )


def test_cert_install_gcp_marker_carries_the_numeric_vm_id() -> None:
    """The gcp marker records the VM's numeric id, mirroring azure's
    vm_resource_id drift check, and cert-install compares it on re-run: a
    replaced VM's id differs, so the material is re-applied even when a
    stale attribute would call it current."""
    recipe = _target_recipe_body(_makefile_text(), "cert-install")
    gcp_at = recipe.index('elif [ "$$kind" = "gcp" ]; then')
    ec2_at = recipe.index('elif [ "$$kind" = "ec2" ]; then', gcp_at)
    gcp_arm = recipe[gcp_at:ec2_at]
    assert '--format="value(id)"' in gcp_arm, (
        "the numeric id comes from the same describe the status read uses"
    )
    marker_compare_at = gcp_arm.index('installed")" != "$$gcp_vm_id"')
    describe_at = gcp_arm.index('--format="value(id)"')
    assert describe_at < marker_compare_at, (
        "the marker is compared against the freshly described id on re-run"
    )
    assert "applied=drifted;" in gcp_arm, (
        "an id mismatch forces the apply path, not just a message"
    )
    # The marker write carries the id, not the record's instance name; the
    # write lives in the shared marker tail after the kind dispatch.
    assert (
        'printf \'%s\\n\' "$$gcp_vm_id" > "$$HOME/.docker/certs/$(INSTANCE)/installed";'
        in recipe
    ), "the marker records the numeric id the gate compares against"
    assert (
        "print(instances.engine_address(repo.find_root(Path.cwd()), '$(INSTANCE)')"
        ".get('instance_name', ''))" not in recipe
    ), "the superseded instance_name marker write is gone, not dead code"


def test_cert_install_gcp_arm_compares_then_reboots_then_waits() -> None:
    """The gcp arm: the drift compare via applied_checksum_matches, an
    already-applied VM done without a reboot, a drifted or absent one reset
    (started first when TERMINATED, which refuses a reset), then the bounded
    wait through the cli's gcp-applied-checksum accessor. No CERTS_SH install
    runs for the kind: certs.sh refuses it."""
    recipe = _target_recipe_body(_makefile_text(), "cert-install")
    gcp_at = recipe.index('elif [ "$$kind" = "gcp" ]; then')
    ec2_at = recipe.index('elif [ "$$kind" = "ec2" ]; then', gcp_at)
    gcp_arm = recipe[gcp_at:ec2_at]
    assert "transport_gcp.applied_checksum_matches" in gcp_arm
    assert "instance_ops.subprocess_runner" in gcp_arm, (
        "the compare runs on the production runner seam"
    )
    assert "instances reset" in gcp_arm
    assert "instances start" in gcp_arm
    assert "TERMINATED" in gcp_arm, "reset refuses a TERMINATED VM: start it instead"
    assert "gcp-applied-checksum" in gcp_arm, "the wait rides the cli accessor"
    assert "CERTS_SH" not in gcp_arm, (
        "the boot-applied flow never runs the certs.sh install"
    )
    assert 'if [ "$$kind" != "gcp" ]; then' in recipe, (
        "the shared CERTS_SH install step is gated off for the gcp kind"
    )
    assert "gcp-zone" in gcp_arm and "gcp-project-id" in gcp_arm, (
        "the zone and project come from the record's own readers"
    )
    # The azure and ec2 arms keep their exact shapes.
    assert "azure-wait-agent" in recipe
    assert "describe-instance-status" in recipe
    azure_marker = (
        "instances.engine_address(repo.find_root(Path.cwd()), '$(INSTANCE)')"
        ".get('vm_resource_id', '')"
    )
    assert azure_marker in recipe
    # The gcp marker carries the VM's numeric id (the gate compares it
    # against a live describe), where azure's carries its record's resource
    # id; the record's instance_name write is superseded, not dead code.
    assert (
        'printf \'%s\\n\' "$$gcp_vm_id" > "$$HOME/.docker/certs/$(INSTANCE)/installed";'
        in recipe
    ), "the gcp marker names the VM's numeric id, the azure marker its resource id"


@pytest.mark.parametrize(
    ("target", "gcp_surface"),
    (
        ("bucket-list", "devcontainer_config.state_store_gcp list"),
        ("bucket-delete", "devcontainer_config.state_store_gcp delete-all"),
    ),
)
def test_fleet_state_targets_dispatch_the_gcp_surface(
    target: str, gcp_surface: str
) -> None:
    """The fleet state targets route an all-gcp fleet to state_store_gcp, keep
    the azure and EC2 surfaces byte-identical, and no longer refuse the kind."""
    recipe = _target_recipe_body(_makefile_text(), target)
    assert gcp_surface in recipe
    assert "devcontainer_config.state_store " in recipe or (
        "devcontainer_config.state_store;" in recipe
    ), "the azure surface keeps its module"
    assert "devcontainer_config.state_bucket" in recipe, (
        "the EC2 surface keeps its module"
    )
    assert "not wired yet" not in recipe, (
        "the gcp refusal is gone; the surface is wired"
    )


def test_bucket_delete_single_instance_gcp_arm_routes_to_state_store_gcp() -> None:
    recipe = _target_recipe_body(_makefile_text(), "bucket-delete")
    assert "devcontainer_config.state_store_gcp delete" in recipe
    assert 'rd_engine_kind)" = "gcp"' in recipe


def test_the_kind_remedies_name_all_three_remote_kinds() -> None:
    """The per-family remedies were written when two remote kinds existed;
    with the gcp surfaces landed, they name all three and point only the ssh
    kind elsewhere."""
    makefile_text = _makefile_text()
    ec2_remedy = _make_variable(makefile_text, "EC2_KIND_REMEDY")
    assert "ec2" in ec2_remedy and "azure" in ec2_remedy and "gcp" in ec2_remedy
    assert "provider slice" not in ec2_remedy
    bucket_remedy = _make_variable(makefile_text, "BUCKET_KIND_REMEDY")
    assert "gcloud storage" in bucket_remedy
    assert "provider slice" not in bucket_remedy
    cert_remedy = _make_variable(makefile_text, "CERT_KIND_REMEDY")
    assert "gcp" in cert_remedy
    assert "provider slice" not in cert_remedy


def test_the_fleet_state_guard_names_all_three_kinds_in_its_mixed_refusal() -> None:
    body = _make_define_body(_makefile_text(), "FLEET_STATE_KIND_GUARD")
    assert "gcloud storage" in body, (
        "the mixed-fleet refusal names the gcp fleet's surface beside the other two"
    )
