"""Every linter and checker here runs with its rules intact.

The policy, stated once: no linter is turned off, loosened, given an ignore
list or pointed away from a path. A finding is fixed in the code or the
document that carries it. The only suppressions the owner approved are the two
bandit skips and the one rule the `assert_used` plugin scopes to the tests tree,
which `tests/test_lint_security.py` pins exactly and ties to their issues; this
module takes that list from there instead of repeating it.

What the tests here pin, in four layers.

1. Config. The linters' own configuration files carry only keys that cannot
   hide a finding: `.pymarkdown.json` enables the front-matter parser
   extension and nothing else (an extension changes how the file is parsed, not
   which rule runs), and every `[tool.*]` table in `pyproject.toml` is limited
   to an approved vocabulary of keys, with the strength-setting values (strict
   typing, rule selection, branch coverage and the coverage floor) held where
   they are or tighter. ruff is the one tool whose width is not a setting: its
   table names no `line-length` and no ignore of any kind, so it runs at its
   default. No other linter has a config file, and no other `pyproject.toml`
   configures ruff.
2. Scope. The Makefile hands each linter every tracked file of its kind: the
   file sets come from `git ls-files`, there is no exclusion list, and no
   linter runs with a severity floor, a skip list or an ignore flag. The tests
   run `make -n` on the real Makefile and compare the files it would hand
   each tool with git's own list. mypy is one of them: it checks every tracked
   Python file (the tests, the scripts, the `.devcontainer` and provider Python,
   the hooks and both packages), not only the two packages.
3. Inline suppressions. No tracked file carries a directive that tells a tool
   to look away from a line: Python comments are read with `tokenize`, so a
   directive named in a string or a docstring is not mistaken for one. The
   shell directives that help shellcheck read a script (`source=<path>` and
   `shell=<dialect>`) suppress nothing and are allowed, `source=/dev/null`
   and `disable=` are not.
4. Behavior. A scratch checkout of the tracked files is seeded with one
   defect at a time (a long line, a bold line standing in for a heading, a
   repeated heading, inline HTML, an em dash, an info-level shell finding, a
   type error), each under a path the old exclusions skipped, and the real lint
   target must fail naming the defect. A clean scratch checkout passes the same targets,
   so a failure is the seed's. The same checkout is handed to the locked ruff, which
   reports the settings it resolves; the width and every ignore or exclusion must be
   what ruff uses when it is given no configuration at all.

Every character the checks look for is built at run time with `chr`, so this
file never contains the dash it forbids.
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tokenize
import tomllib
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from gitfixtures import hermetic_git_env, tracked_files
from markdown_blocks import collapse
from test_lint_security import _SKIPS as BANDIT_APPROVED_SKIPS

_ROOT = find_root(Path(__file__).resolve().parent)
_EM_DASH = chr(0x2014)

# A bounded safety net for the subprocesses this module runs, configurable per the
# repository rule that no timeout is hard coded. Not a readiness wait.
_TIMEOUT_ENV_VAR = "LINT_POLICY_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 300.0


def _timeout() -> float:
    return read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)


def _git(root: Path, *args: str) -> str:
    done = subprocess.run(
        [resolve_executable("git"), "-C", str(root), *args],
        capture_output=True,
        text=True,
        check=False,
        env=hermetic_git_env(os.environ),
        timeout=_timeout(),
    )
    assert done.returncode == 0, f"git {' '.join(args)} failed: {done.stderr}"
    return done.stdout


def _tracked(root: Path = _ROOT, *pathspec: str) -> list[str]:
    """Every file git tracks under `root`, optionally narrowed by `pathspec`."""
    return tracked_files(root, *pathspec, timeout=_timeout())


def _read(root: Path, relative: str) -> str:
    return (root / relative).read_text(encoding="utf-8")


_SHELL_SHEBANG = re.compile(rb"#!\s*(?:/usr/bin/env\s+)?(?:\S*/)?(?:ba|da|k)?sh\b")
# A first line that starts Python: python, pypy, or `uv run`, which runs a script under
# Python. `.*` before the name lets `env`, `env -S` and its flags, a path and a CRLF
# ending through; the pattern is matched from the start of the line, so a shebang on a
# later line does not count.
_PYTHON_SHEBANG = re.compile(rb"#!.*\b(?:python|pypy|uv\s+run\b)")


def _first_line(root: Path, relative: str) -> bytes:
    """The first line of a tracked file, up to 200 bytes; empty for a symlink or a
    directory."""
    path = root / relative
    if path.is_symlink() or not path.is_file():
        return b""
    with path.open("rb") as handle:
        return handle.readline(200)


def _is_shell_script(root: Path, relative: str) -> bool:
    """True for a `.sh` file and for any tracked file whose first line is a shell
    shebang."""
    return (
        relative.endswith(".sh")
        or _SHELL_SHEBANG.match(_first_line(root, relative)) is not None
    )


def _suffixless_python_scripts(root: Path = _ROOT) -> list[str]:
    """The tracked files with no `.py` suffix whose first line is a Python shebang.

    `TYPE_FILES` is every tracked `*.py`, so such a file would escape mypy.
    """
    return [
        name
        for name in _tracked(root)
        if not name.endswith(".py") and _PYTHON_SHEBANG.match(_first_line(root, name))
    ]


def _shell_scripts(root: Path = _ROOT) -> list[str]:
    return [name for name in _tracked(root) if _is_shell_script(root, name)]


# ---------------------------------------------------------------------------
# Layer 1: configuration
# ---------------------------------------------------------------------------

# Config files of linters this repository does not use. One appearing means a second
# place a rule could be switched off; the repository's linters read `pyproject.toml`
# and `.pymarkdown.json` and nothing else.
_FOREIGN_LINTER_CONFIGS = frozenset(
    {
        ".codespellrc",
        ".shellcheckrc",
        "actionlint.yaml",
        "actionlint.yml",
        ".actionlint.yaml",
        ".actionlint.yml",
        ".markdownlint.json",
        ".markdownlint.jsonc",
        ".markdownlint.yaml",
        ".markdownlint.yml",
        ".markdownlint-cli2.jsonc",
        ".markdownlint-cli2.yaml",
        ".markdownlintignore",
        ".pymarkdown",
        ".pymarkdown.yaml",
        ".pymarkdown.yml",
        "ruff.toml",
        ".ruff.toml",
        "mypy.ini",
        ".mypy.ini",
        "setup.cfg",
        "tox.ini",
        ".coveragerc",
        ".bandit",
        ".banditrc",
        "pytest.ini",
        ".flake8",
        ".pylintrc",
        ".yamllint",
        ".yamllint.yaml",
        ".yamllint.yml",
        ".eslintrc",
        ".eslintrc.json",
        ".eslintignore",
        ".prettierignore",
        ".tflint.hcl",
        ".trivyignore",
        ".checkov.yaml",
        ".checkov.yml",
        ".gitleaksignore",
    }
)


def test_no_other_linter_has_a_config_file() -> None:
    found = [name for name in _tracked() if Path(name).name in _FOREIGN_LINTER_CONFIGS]
    assert not found, (
        f"linter config files outside pyproject.toml and .pymarkdown.json: {found}"
    )


def test_pymarkdown_runs_with_its_defaults() -> None:
    """Only the front-matter parser extension is configured, and no rule is.

    The extension makes the parser read a `---` block at the top of a skill as
    YAML metadata instead of as a thematic break and a heading. It changes what
    the file is parsed as, not which rule runs, so every rule keeps its default.
    """
    config = json.loads(_read(_ROOT, ".pymarkdown.json"))
    assert config == {"extensions": {"front-matter": {"enabled": True}}}


# The keys each `[tool.*]` table of pyproject.toml may carry. A leaf is `{}`. A key not
# named here (an ignore, an exclude, an omit, a per-file override, a new tool table)
# fails the test below and has to be argued for.
_APPROVED_TOOL_KEYS: dict[str, Any] = {
    "uv": {"package": {}},
    "pytest": {
        "ini_options": {
            "testpaths": {},
            "pythonpath": {},
            "required_plugins": {},
            "timeout_method": {},
        }
    },
    "coverage": {
        "run": {"branch": {}, "source": {}},
        "report": {"fail_under": {}, "show_missing": {}},
    },
    "ruff": {"target-version": {}, "lint": {"select": {}}},
    "mypy": {"python_version": {}, "strict": {}},
    "bandit": {"skips": {}, "assert_used": {"skips": {}}},
}


def _pyproject() -> dict[str, Any]:
    return tomllib.loads(_read(_ROOT, "pyproject.toml"))


def _unapproved(
    actual: dict[str, Any], approved: dict[str, Any], prefix: str
) -> list[str]:
    """The dotted names of every key in `actual` that `approved` does not name."""
    found: list[str] = []
    for key, value in actual.items():
        dotted = f"{prefix}.{key}"
        if key not in approved:
            found.append(dotted)
        elif isinstance(value, dict):
            found.extend(_unapproved(value, approved[key], dotted))
    return found


def test_pyproject_tool_tables_carry_only_approved_keys() -> None:
    assert _unapproved(_pyproject()["tool"], _APPROVED_TOOL_KEYS, "tool") == []


def test_the_bandit_allowlist_is_the_approved_skips() -> None:
    assert sorted(_pyproject()["tool"]["bandit"]["skips"]) == sorted(
        BANDIT_APPROVED_SKIPS
    )


def test_the_rule_strength_settings_are_not_loosened() -> None:
    tool = _pyproject()["tool"]
    assert tool["mypy"]["strict"] is True
    assert {"E", "F", "I", "B", "UP"} <= set(tool["ruff"]["lint"]["select"])
    assert tool["coverage"]["run"]["branch"] is True
    assert tool["coverage"]["report"]["fail_under"] >= 90


def test_no_other_pyproject_configures_ruff() -> None:
    """ruff reads the nearest `pyproject.toml` that has a `[tool.ruff]` table.

    One below the root would replace the root's settings for every file under it, which
    is a second place a width or an ignore could be set. The root is the one that
    configures ruff.
    """
    configuring = [
        name
        for name in _tracked(_ROOT, "*pyproject.toml")
        if Path(name).name == "pyproject.toml"
        and name != "pyproject.toml"
        and "ruff" in tomllib.loads(_read(_ROOT, name)).get("tool", {})
    ]
    assert configuring == []


# ---------------------------------------------------------------------------
# Layer 2: scope
# ---------------------------------------------------------------------------


def _makefile() -> str:
    return _read(_ROOT, "Makefile")


def _assignment(name: str) -> str:
    match = re.search(rf"^{name}\s*[?:]?=\s*(.+)$", _makefile(), re.MULTILINE)
    assert match is not None, f"no `{name}` assignment in the Makefile"
    return match.group(1).strip()


def test_the_makefile_keeps_no_exclusion_list() -> None:
    assert "LINT_EXCLUDES" not in _makefile()


_FILE_SET_VARIABLES = (
    "MD_FILES",
    "SH_FILES",
    "JSON_FILES",
    "PROSE_FILES",
    "TYPE_FILES",
)

# What would narrow a file set: a find exclusion, a grep filter, a pathspec exclusion,
# or a tree named for skipping.
_EXCLUSION_MARKERS = (
    "-not ",
    "grep -v",
    ":(exclude)",
    "':!",
    "devbench",
    "node_modules",
    "repos/",
)


@pytest.mark.parametrize("variable", _FILE_SET_VARIABLES)
def test_each_file_set_comes_from_git_and_names_no_exclusion(variable: str) -> None:
    derivation = _assignment(variable)
    assert "git ls-files" in derivation, f"{variable} must list the tracked files"
    assert "find " not in derivation, f"{variable} must not walk the working tree"
    named = [marker for marker in _EXCLUSION_MARKERS if marker in derivation]
    assert not named, f"{variable} names an exclusion: {named}"


def test_the_spelling_check_reads_the_same_files_as_the_markdown_check() -> None:
    """SPELL_FILES is the one override a caller may set, to check a set the repo does
    not own."""
    assert _assignment("SPELL_FILES") == "$(MD_FILES)"


# Flags that switch a rule off, floor its severity, skip a path or hide a finding. The
# long forms mean the same wherever they appear, the short forms belong to one tool
# each.
_NARROWING_FLAGS = (
    "--severity",
    "--severity-level",
    "--level",
    "--confidence",
    "--confidence-level",
    "--select",
    "--extend-select",
    "--disable-error-code",
    "--exclude",
    "--extend-exclude",
    "--exclude-file",
    "--ignore",
    "--extend-ignore",
    "--ignore-words",
    "--ignore-words-list",
    "--ignore-regex",
    "--ignore-multiline-regex",
    "--skip",
    "--disable",
    "--disable-rules",
    "--include",
    "--no-strict",
    "--set",
    "--ignore-missing-imports",
    "--exit-zero",
    "--exit-code=0",
    "-ignore",
    "-shellcheck=",
    "-pyflakes=",
)
_TOOL_NARROWING_FLAGS = {
    "MARKDOWN_LINT": ("-d",),
    "SPELL_LINT": ("-S", "-x", "-L", "-I"),
    "SHELL_LINT": ("-S", "-e", "-i"),
    "SECURITY_LINT": ("-s", "-x", "-t", "-l", "-ll", "-lll", "-i", "-ii", "-iii"),
}


def _narrowing(text: str, variable: str) -> list[str]:
    """The flags in `text` that would narrow the tool `variable` names."""
    flags = _NARROWING_FLAGS + _TOOL_NARROWING_FLAGS.get(variable, ())
    alternatives = "|".join(re.escape(flag) for flag in flags)
    return re.findall(rf"(?<![\w-])(?:{alternatives})(?![\w-])", text)


# The exact command each linter runs as. A flag the denylist above does not know about
# still changes this value, so it cannot slip in: the denylist is the second line of
# defense, this pin is the first.
_PINNED_LINT_COMMANDS = {
    "MARKDOWN_LINT": "$(UVX) pymarkdownlnt --config .pymarkdown.json",
    "SPELL_LINT": "$(UVX) codespell --builtin clear,rare,en-GB_to_en-US",
    "SHELL_LINT": "$(UVX) --from shellcheck-py shellcheck -x",
    "PYTHON_LINT": "uv run --group dev ruff",
    "TYPE_LINT": "uv run --group dev mypy",
    "SECURITY_LINT": "uv run --group dev bandit",
    "WORKFLOW_LINT": "$(UVX) --from actionlint-py --with shellcheck-py actionlint",
}
_LINT_COMMAND_VARIABLES = tuple(_PINNED_LINT_COMMANDS)


@pytest.mark.parametrize("variable", _LINT_COMMAND_VARIABLES)
def test_each_lint_command_is_exactly_the_pinned_one(variable: str) -> None:
    assert _assignment(variable) == _PINNED_LINT_COMMANDS[variable]


# Every way a Makefile can assign a variable. The name is not part of a longer word and
# not a `$(NAME)` use, so using a lint command is not assigning it.
_ASSIGNMENT_OPERATORS = ("=", "?=", ":=", "::=", "+=", "!=")
_ASSIGNMENT_OPERATOR = r"(?P<operator>::=|[:?+!]?=)(?!=)"
_NOT_PART_OF_A_NAME = r"(?<![\w$.-])"


def _assignments(text: str, name: str) -> list[str]:
    """The operator of each assignment to `name` in `text`, wherever on a line it
    sits."""
    pattern = rf"{_NOT_PART_OF_A_NAME}{re.escape(name)}\s*{_ASSIGNMENT_OPERATOR}"
    return [match.group("operator") for match in re.finditer(pattern, text)]


def _lint_assignment_problems(text: str) -> list[str]:
    """What is wrong with the way `text` assigns the lint commands.

    Each command is assigned once, with `?=`, and nowhere else. The pin reads the first
    assignment, so a second line (`SPELL_LINT += --skip=docs`) would narrow the tool and
    leave the pin untouched; a `:=` or `::=` line would replace it, and `+=` or `!=`
    extend or compute it. A variable that names a tool and the pin does not know is
    refused too.
    """
    named = (
        rf"{_NOT_PART_OF_A_NAME}(?P<name>[A-Z][A-Z0-9_]*_LINT)\s*{_ASSIGNMENT_OPERATOR}"
    )
    defined = {match.group("name") for match in re.finditer(named, text)}
    problems = []
    for name in sorted(defined | set(_PINNED_LINT_COMMANDS)):
        operators = _assignments(text, name)
        if operators != ["?="]:
            problems.append(
                f"{name} is assigned by {operators}; it takes one `?=` line and no more"
            )
        if name not in _PINNED_LINT_COMMANDS:
            problems.append(f"{name} is defined but not pinned")
    return problems


def test_the_makefile_assigns_each_lint_command_once_and_only_once() -> None:
    assert _lint_assignment_problems(_makefile()) == []


@pytest.mark.parametrize("operator", _ASSIGNMENT_OPERATORS)
@pytest.mark.parametrize("variable", _LINT_COMMAND_VARIABLES)
def test_a_second_assignment_of_a_lint_command_is_refused(
    variable: str, operator: str
) -> None:
    """`SPELL_LINT += --skip=docs` leaves the first line, the one the pin reads,
    untouched."""
    seeded = f"{_makefile()}\n{variable} {operator} --skip=docs\n"
    assert _lint_assignment_problems(seeded), f"`{variable} {operator}` is not refused"


_SEEDED_PLACES = {
    "override": "override SPELL_LINT += --skip=docs",
    "export": "export SPELL_LINT := $(SPELL_LINT) --skip=docs",
    "indented": "  SPELL_LINT += --skip=docs",
    "target-specific": "lint-spell: SPELL_LINT += --skip=docs",
    "eval": "$(eval SPELL_LINT += --skip=docs)",
    "recipe": '\t@SPELL_LINT="codespell --skip=docs" $(MAKE) lint-spell',
}


@pytest.mark.parametrize("line", _SEEDED_PLACES.values(), ids=list(_SEEDED_PLACES))
def test_an_assignment_is_refused_wherever_the_makefile_puts_it(line: str) -> None:
    assert _lint_assignment_problems(f"{_makefile()}\n{line}\n")


@pytest.mark.parametrize("operator", _ASSIGNMENT_OPERATORS)
def test_a_lint_command_variable_the_pin_does_not_name_is_refused(
    operator: str,
) -> None:
    assert _lint_assignment_problems(
        f"{_makefile()}\nEXTRA_LINT {operator} codespell\n"
    )


def test_using_a_lint_command_is_not_assigning_it() -> None:
    uses = "lint-spell:\n\t@$(SPELL_LINT) $(SPELL_FILES)\n\t@echo $(SPELL_LINT)\n"
    assert _lint_assignment_problems(f"{_makefile()}\n{uses}") == []


@pytest.mark.parametrize("variable", _LINT_COMMAND_VARIABLES)
def test_no_lint_command_carries_a_flag_that_narrows_it(variable: str) -> None:
    command = _assignment(variable)
    assert _narrowing(command, variable) == [], f"{variable} is `{command}`"


# A flag that narrows a tool, in the long form a seeded Makefile could carry.
_SEEDED_NARROWING = (
    ("SECURITY_LINT", "uv run --group dev bandit --severity-level high"),
    ("SECURITY_LINT", "uv run --group dev bandit --level high"),
    ("SECURITY_LINT", "uv run --group dev bandit --confidence high"),
    ("SECURITY_LINT", "uv run --group dev bandit --confidence-level high"),
    ("PYTHON_LINT", "uv run --group dev ruff --select E"),
    ("PYTHON_LINT", "uv run --group dev ruff --extend-select E"),
    ("TYPE_LINT", "uv run --group dev mypy --disable-error-code=misc"),
)


@pytest.mark.parametrize(
    ("variable", "command"),
    _SEEDED_NARROWING,
    ids=[row[1].split(" dev ")[1] for row in _SEEDED_NARROWING],
)
def test_the_flag_denylist_catches_a_long_flag_that_narrows(
    variable: str, command: str
) -> None:
    assert _narrowing(command, variable), (
        f"`{command}` narrows {variable} and is not caught"
    )


def test_the_flag_denylist_does_not_catch_the_pinned_commands() -> None:
    for variable, command in _PINNED_LINT_COMMANDS.items():
        assert _narrowing(command, variable) == [], f"{variable} is `{command}`"


def _recipe(target: str) -> str:
    match = re.search(
        rf"^{re.escape(target)}:.*\n((?:\t.*\n|\n(?=\t))*)", _makefile(), re.M
    )
    assert match is not None, f"no `{target}` recipe in the Makefile"
    return match.group(1)


# Each lint target, with the command variable of the tool it runs (none for the two
# checkers this repository wrote itself, whose only flags are the file names).
_LINT_TARGETS = {
    "lint-md": "MARKDOWN_LINT",
    "lint-sh": "SHELL_LINT",
    "lint-json": "",
    "lint-spell": "SPELL_LINT",
    "lint-prose": "",
    "lint-python": "PYTHON_LINT",
    "lint-types": "TYPE_LINT",
    "lint-security": "SECURITY_LINT",
    "lint-workflows": "WORKFLOW_LINT",
}


@pytest.mark.parametrize(("target", "variable"), sorted(_LINT_TARGETS.items()))
def test_no_lint_recipe_swallows_a_failure_or_passes_a_narrowing_flag(
    target: str, variable: str
) -> None:
    recipe = _recipe(target)
    assert "|| true" not in recipe, f"{target} swallows a failure"
    assert "|| :" not in recipe, f"{target} swallows a failure"
    assert _narrowing(recipe, variable) == [], f"{target} passes a narrowing flag"


def test_the_shell_check_is_handed_the_shell_files_and_nothing_else() -> None:
    assert re.search(r"^\t@\$\(SHELL_LINT\) \$\(SH_FILES\)$", _recipe("lint-sh"), re.M)


def _dry_run_files(target: str, tool: str, known: list[str]) -> list[str]:
    """The tracked files `make -n <target>` would hand `tool`, the words after its
    name."""
    done = subprocess.run(
        [resolve_executable("make"), "-n", "-s", target],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=hermetic_git_env(os.environ),
        timeout=_timeout(),
    )
    assert done.returncode == 0, done.stderr
    # A command runs the tool when one of its words ends with the tool's name, so a
    # progress line that merely names the tool is not mistaken for the command.
    commands = [
        tokens
        for tokens in (
            shlex.split(line) for line in done.stdout.splitlines() if tool in line
        )
        if any(token.endswith(tool) for token in tokens)
    ]
    assert len(commands) == 1, f"expected one `{tool}` command in:\n{done.stdout}"
    known_set = set(known)
    tokens = commands[0]
    first = next(index for index, token in enumerate(tokens) if token.endswith(tool))
    # The value of --config is the tool's own configuration, not a file it checks.
    return [
        token
        for index, token in enumerate(tokens[first + 1 :], start=first + 1)
        if token in known_set and tokens[index - 1] != "--config"
    ]


_FILE_SET_TARGETS = (
    ("lint-md", "pymarkdownlnt", lambda: _tracked(_ROOT, "*.md")),
    ("lint-spell", "codespell", lambda: _tracked(_ROOT, "*.md")),
    ("lint-json", "lint-json.py", lambda: _tracked(_ROOT, "*.json")),
    ("lint-prose", "lint-prose.py", lambda: _tracked(_ROOT)),
    ("lint-sh", "shellcheck", _shell_scripts),
    ("lint-types", "mypy", lambda: _tracked(_ROOT, "*.py")),
)


@pytest.mark.parametrize(
    ("target", "tool", "expected"),
    _FILE_SET_TARGETS,
    ids=[row[0] for row in _FILE_SET_TARGETS],
)
def test_each_target_is_handed_every_tracked_file_of_its_kind(
    target: str, tool: str, expected: Any
) -> None:
    wanted = expected()
    handed = _dry_run_files(target, tool, _tracked())
    assert sorted(handed) == wanted
    assert len(handed) == len(set(handed)), f"{target} hands a file over twice"


def test_every_tracked_shell_script_is_checked_whatever_its_name() -> None:
    """A script is found by its shebang, so one with no `.sh` suffix is a shell script
    too.

    The repository need track none of that kind; `_SHELL_SEEDS` seeds one and the shell
    lint fails on it, which is the proof that the search reaches a script by its first
    line.
    """
    handed = _dry_run_files("lint-sh", "shellcheck", _tracked())
    assert set(_shell_scripts()) <= set(handed)


def test_the_shebang_search_runs_only_when_git_lists_a_file() -> None:
    """Without `-r`, `xargs` runs awk once over nothing, and awk then reads its
    stdin."""
    assert "xargs -0 -r awk" in _assignment("SH_FILES")


_NEEDS_QUOTING = re.compile(r"[\s\"'`$&|;<>()*?\[\]{}#%!~\\^]")


@pytest.mark.parametrize("name", ["a b.md", "a'b", "a$b", "a;b", "a*.md", "a\tb"])
def test_the_file_name_check_flags_a_name_that_needs_quoting(name: str) -> None:
    assert _NEEDS_QUOTING.search(name)


@pytest.mark.parametrize("name", ["a-b_c.d/e@f+g=h,i:j", ".claude/hooks/x.py"])
def test_the_file_name_check_passes_a_plain_name(name: str) -> None:
    assert not _NEEDS_QUOTING.search(name)


def test_no_tracked_file_name_needs_quoting() -> None:
    """The make word lists split on whitespace and hand each word to a shell."""
    assert [name for name in _tracked(_ROOT) if _NEEDS_QUOTING.search(name)] == []


# ---------------------------------------------------------------------------
# Layer 3: inline suppressions
# ---------------------------------------------------------------------------

_PYTHON_DIRECTIVE = re.compile(
    r"\bnoqa\b|\bnosec\b|\bskipcq\b|type:\s*ignore|pragma:\s*no\s*(?:cover|branch)"
    r"|\b(?:pylint|pyright|ruff|flake8|isort|fmt|yapf|black|coverage):"
    r"\s*(?:disable|ignore|off|skip|noqa)"
    r"|\bmypy:\s*\S",
    re.IGNORECASE,
)

_COMMENT_DIRECTIVE = re.compile(
    r"\bnoqa\b|\bnosec\b|\bnosemgrep\b|\bnolint\b|\bskipcq\b"
    r"|shellcheck\s+disable\s*=|shellcheck\s+source\s*=\s*/dev/null"
    r"|tflint-ignore|checkov:skip|tfsec:ignore|trivy:ignore"
    r"|codespell:\s*ignore|codespell-ignore|eslint-disable|@ts-ignore|@ts-nocheck"
    r"|prettier-ignore",
    re.IGNORECASE,
)

_MARKDOWN_DIRECTIVE = re.compile(
    r"<!--\s*(?:pymarkdown|markdownlint|codespell)", re.IGNORECASE
)


def _python_suppressions(source: str) -> list[tuple[int, str]]:
    """`(line, comment)` for each COMMENT token carrying a suppression directive.

    `tokenize` yields comments only, so a directive that a string, a docstring or
    a test fixture merely spells out is not reported.
    """
    found: list[tuple[int, str]] = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT and _PYTHON_DIRECTIVE.search(token.string):
            found.append((token.start[0], token.string.strip()))
    return found


def _text_suppressions(name: str, text: str) -> list[tuple[int, str]]:
    """`(line, text)` for each comment in a non-Python file that carries a directive."""
    found: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if name.endswith(".md"):
            if _MARKDOWN_DIRECTIVE.search(line):
                found.append((number, line.strip()))
        elif name.endswith((".js", ".mjs")):
            comment = line[line.find("//") :] if "//" in line else ""
            if comment and _COMMENT_DIRECTIVE.search(comment):
                found.append((number, line.strip()))
        elif name.endswith(".json"):
            continue
        elif "#" in line and _COMMENT_DIRECTIVE.search(line[line.index("#") :]):
            found.append((number, line.strip()))
    return found


def test_no_tracked_file_carries_an_inline_suppression() -> None:
    offenders: list[str] = []
    for name in _tracked():
        path = _ROOT / name
        if path.is_symlink() or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        hits = (
            _python_suppressions(text)
            if name.endswith(".py")
            else _text_suppressions(name, text)
        )
        offenders.extend(f"{name}:{number}: {line}" for number, line in hits)
    assert not offenders, "inline suppressions found:\n" + "\n".join(offenders)


@pytest.mark.parametrize(
    "comment",
    [
        "# noqa: E501",
        "# nosec B105",
        "# type: ignore[arg-type]",
        "# pragma: no cover",
        "# pylint: disable=unused-import",
        "# fmt: off",
        "# mypy: allow-untyped-defs",
        "# mypy: strict=False",
        "# mypy: disable-error-code=misc",
        "# mypy: ignore-errors",
    ],
)
def test_the_python_scan_reports_a_directive_in_a_comment(comment: str) -> None:
    assert _python_suppressions(f"value = 1  {comment}\n") != []


def test_the_python_scan_ignores_a_directive_spelled_in_a_string() -> None:
    assert _python_suppressions('text = "# noqa: E501"\n') == []


@pytest.mark.parametrize(
    ("name", "line"),
    [
        ("run.sh", "# shellcheck disable=SC2016"),
        ("run.sh", "# shellcheck source=/dev/null"),
        ("notes.md", "<!-- pymarkdown disable-next-line MD013 -->"),
        ("notes.md", "<!-- markdownlint-disable -->"),
        ("main.tf", "# tflint-ignore: terraform_required_version"),
        ("ci.yml", "# nosemgrep"),
    ],
)
def test_the_text_scan_reports_a_directive_in_a_comment(name: str, line: str) -> None:
    assert _text_suppressions(name, f"{line}\n") != []


@pytest.mark.parametrize(
    "line",
    ["# shellcheck source=lib.sh", "# shellcheck shell=bash", "# an ordinary comment"],
)
def test_the_text_scan_allows_the_directives_that_only_help_shellcheck_read(
    line: str,
) -> None:
    assert _text_suppressions("run.sh", f"{line}\n") == []


# ---------------------------------------------------------------------------
# Layer 4: behavior, against a scratch checkout of the tracked files
# ---------------------------------------------------------------------------


def _checkout_copy(destination: Path) -> Path:
    """A git repository at `destination` holding a copy of every tracked file."""
    for name in _tracked():
        source = _ROOT / name
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if source.is_symlink():
            os.symlink(os.readlink(source), target)
        else:
            shutil.copy2(source, target)
    _git(destination, "init", "-q")
    _git(destination, "add", "-f", ".")
    return destination


@pytest.fixture(scope="module")
def clean_checkout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _checkout_copy(tmp_path_factory.mktemp("lint-clean"))


def _seeded_checkout(clean: Path, destination: Path, seeds: dict[str, str]) -> Path:
    # A tool's cache is not a tracked file, so a check that ran in `clean` leaves none
    # behind.
    shutil.copytree(
        clean, destination, symlinks=True, ignore=shutil.ignore_patterns(".mypy_cache")
    )
    for name, content in seeds.items():
        path = destination / name
        path.parent.mkdir(parents=True, exist_ok=True)
        existing = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(existing + content, encoding="utf-8")
        _git(destination, "add", "-f", name)
    return destination


def _make(
    checkout: Path, target: str, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [resolve_executable("make"), target],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
        env={**hermetic_git_env(os.environ), **(env or {})},
        timeout=_timeout(),
    )


_LONG_LINE = (
    "A seeded paragraph line that runs on well past the eighty column limit. " * 3
)
_SEEDS_FOR_MARKDOWN: dict[str, tuple[str, str, str]] = {
    "a long line": ("docs/seeded-long-line.md", f"# Seed\n\n{_LONG_LINE}\n", "MD013"),
    "a bold line standing in for a heading": (
        "docs/seeded-bold-heading.md",
        "# Seed\n\n**Bold words standing in for a heading**\n\nBody text.\n",
        "MD036",
    ),
    "a heading repeated under another parent": (
        "docs/seeded-repeated-heading.md",
        "# First\n\n## Same\n\nText.\n\n# Second\n\n## Same\n\nText.\n",
        "MD024",
    ),
    "inline HTML": (
        "docs/seeded-inline-html.md",
        "# Seed\n\n<details>\n<summary>Open</summary>\n\nHidden text.\n\n</details>\n",
        "MD033",
    ),
    "a long line under repos/": (
        "repos/seed/README.md",
        f"# Seed\n\n{_LONG_LINE}\n",
        "MD013",
    ),
    "a long line under node_modules/": (
        "node_modules/seed/README.md",
        f"# Seed\n\n{_LONG_LINE}\n",
        "MD013",
    ),
    "a long line under devbench/": (
        "devbench/seed.md",
        f"# Seed\n\n{_LONG_LINE}\n",
        "MD013",
    ),
    "a long line under tests/": (
        "tests/seeded.md",
        f"# Seed\n\n{_LONG_LINE}\n",
        "MD013",
    ),
    "a long line in a skill": (
        ".agents/skills/gd-help/SKILL.md",
        f"\n{_LONG_LINE}\n",
        "MD013",
    ),
}


def test_a_clean_checkout_passes_the_markdown_lint(clean_checkout: Path) -> None:
    done = _make(clean_checkout, "lint-md")
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("defect", sorted(_SEEDS_FOR_MARKDOWN))
def test_the_markdown_lint_fails_on(
    defect: str, clean_checkout: Path, tmp_path: Path
) -> None:
    path, content, rule = _SEEDS_FOR_MARKDOWN[defect]
    checkout = _seeded_checkout(clean_checkout, tmp_path / "seeded", {path: content})
    done = _make(checkout, "lint-md")
    assert done.returncode != 0, f"`make lint-md` passed with {defect} in {path}"
    assert rule in done.stdout + done.stderr
    assert path in done.stdout + done.stderr


_DASH_SEEDS: dict[str, tuple[str, str]] = {
    "a skill": (
        ".agents/skills/gd-help/SKILL.md",
        f"\nA clause{_EM_DASH}split here.\n",
    ),
    "a document": ("docs/devcontainer.md", f"\nA clause{_EM_DASH}split here.\n"),
    "a markdown fixture under tests/": (
        "tests/data/deleted-documents.md",
        f"a{_EM_DASH}b\n",
    ),
    "CLAUDE.md": ("CLAUDE.md", f"\nA clause{_EM_DASH}split here.\n"),
    "a fenced code block": (
        "docs/seeded-fence.md",
        f"# Seed\n\n```sh\necho a{_EM_DASH}b\n```\n",
    ),
    "a Python comment": ("tests/conftest.py", f"\n# a clause{_EM_DASH}split here\n"),
    "a shell script": (
        ".devcontainer/project-setup.sh",
        f"\n# a clause{_EM_DASH}split here\n",
    ),
    "a workflow": (".github/workflows/ci.yml", f"\n# a clause{_EM_DASH}split here\n"),
}


def test_a_clean_checkout_passes_the_dash_check(clean_checkout: Path) -> None:
    done = _make(clean_checkout, "lint-prose")
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("where", sorted(_DASH_SEEDS))
def test_the_dash_check_fails_on_an_em_dash_in(
    where: str, clean_checkout: Path, tmp_path: Path
) -> None:
    path, content = _DASH_SEEDS[where]
    checkout = _seeded_checkout(clean_checkout, tmp_path / "seeded", {path: content})
    done = _make(checkout, "lint-prose")
    assert done.returncode != 0, f"`make lint-prose` passed with an em dash in {path}"
    assert path in done.stderr
    assert "em dash" in done.stderr


_SHELL_SEEDS: dict[str, tuple[str, str]] = {
    "a script with a .sh suffix": (
        ".devcontainer/seeded.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\necho '$HOME'\n",
    ),
    "a script with no suffix": (
        ".devcontainer/seeded-script",
        "#!/usr/bin/env bash\nset -euo pipefail\necho '$HOME'\n",
    ),
}


def test_a_clean_checkout_passes_the_shell_lint(clean_checkout: Path) -> None:
    done = _make(clean_checkout, "lint-sh")
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("defect", sorted(_SHELL_SEEDS))
def test_the_shell_lint_fails_on_an_info_level_finding_in(
    defect: str, clean_checkout: Path, tmp_path: Path
) -> None:
    path, content = _SHELL_SEEDS[defect]
    checkout = _seeded_checkout(clean_checkout, tmp_path / "seeded", {path: content})
    done = _make(checkout, "lint-sh")
    assert done.returncode != 0, f"`make lint-sh` passed with an info finding in {path}"
    assert "SC2016" in done.stdout + done.stderr
    assert path in done.stdout + done.stderr


# One type error under each kind of Python file git tracks, each in a new file so the
# seed is not hidden behind a `raise SystemExit` that ends a script (mypy does not read
# code after one). The file names differ because mypy refuses two files that would be
# the same top-level module. The tests get a missing annotation, which only strict
# typing reports.
_MISSING_ANNOTATION = "def seeded(value):\n    return value\n"
_WRONG_TYPE = 'SEEDED: int = "text"\n'
_TYPE_SEEDS: dict[str, tuple[str, str, str]] = {
    "a test module": ("tests/seeded_types.py", _MISSING_ANNOTATION, "no-untyped-def"),
    "a test data module": ("tests/data/seeded_types.py", _WRONG_TYPE, "assignment"),
    "a devcontainer script": (
        ".devcontainer/seeded-types.py",
        _WRONG_TYPE,
        "assignment",
    ),
    "a hook": (".claude/hooks/seeded_hook_types.py", _WRONG_TYPE, "assignment"),
    "a provider script": (
        "provider/azure/modules/compute/seeded-provider-types.py",
        _WRONG_TYPE,
        "assignment",
    ),
    "the devcontainer_config package": (
        ".claude/plugins/devcontainer/scripts/devcontainer_config/seeded_types.py",
        _WRONG_TYPE,
        "assignment",
    ),
    "the gd_kit package": (
        "packages/gd-kit/src/gd_kit/seeded_types.py",
        _WRONG_TYPE,
        "assignment",
    ),
}


@pytest.fixture(scope="module")
def type_check_environment(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """A project environment kept under pytest's temporary root, shared by the runs
    below.

    The Makefile names the environment after the checkout directory and keeps it in the
    home directory, which a scratch checkout's name would litter.
    """
    return {
        "UV_PROJECT_ENVIRONMENT": str(
            tmp_path_factory.mktemp("lint-types-env") / "venv"
        )
    }


def test_no_tracked_python_script_escapes_the_type_check_for_want_of_a_suffix() -> None:
    assert _suffixless_python_scripts() == []


# Every spelling of a first line that starts a Python interpreter, each a file with no
# `.py` suffix and so outside `TYPE_FILES`: a path, `env`, a CRLF line ending, `env -S`
# with flags, `uv run --script` (which runs the file under Python) and pypy.
_PYTHON_SHEBANGS = {
    "path": b"#!/usr/bin/python\nprint(1)\n",
    "env": b"#!/usr/bin/env python3\nprint(1)\n",
    "crlf": b"#!/usr/bin/env python3\r\nprint(1)\r\n",
    "env-split-string": b"#!/usr/bin/env -S python3 -u\nprint(1)\n",
    "uv-script": b"#!/usr/bin/env -S uv run --script\nprint(1)\n",
    "pypy": b"#!/usr/bin/pypy3\nprint(1)\n",
    "env-pypy": b"#!/usr/bin/env pypy\nprint(1)\n",
}
_NOT_PYTHON_SCRIPTS = {
    "shell": b"#!/bin/sh\necho 1\n",
    "no-shebang": b"python is not a shebang here\n",
    "shebang-on-a-later-line": b"echo 1\n#!/usr/bin/env python3\n",
    "empty": b"",
}


def _tracked_checkout(parent: Path, files: dict[str, bytes]) -> Path:
    """A scratch repository that tracks `files`, made through the module `_git`
    helper."""
    root = parent / "repo"
    root.mkdir()
    for name, content in files.items():
        (root / name).write_bytes(content)
    _git(root, "init", "-q")
    _git(root, "add", ".")
    return root


@pytest.mark.parametrize(
    "content", _PYTHON_SHEBANGS.values(), ids=list(_PYTHON_SHEBANGS)
)
def test_the_suffixless_script_check_finds_a_python_shebang(
    tmp_path: Path, content: bytes
) -> None:
    root = _tracked_checkout(tmp_path, {"tool": content, "module.py": content})
    assert _suffixless_python_scripts(root) == ["tool"]


@pytest.mark.parametrize(
    "content", _NOT_PYTHON_SCRIPTS.values(), ids=list(_NOT_PYTHON_SCRIPTS)
)
def test_the_suffixless_script_check_leaves_other_files_alone(
    tmp_path: Path, content: bytes
) -> None:
    root = _tracked_checkout(tmp_path, {"tool": content})
    assert _suffixless_python_scripts(root) == []


def test_a_clean_checkout_passes_the_type_check(
    clean_checkout: Path, type_check_environment: dict[str, str]
) -> None:
    done = _make(clean_checkout, "lint-types", type_check_environment)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_type_check_fails_on_an_error_in_every_kind_of_python_file(
    clean_checkout: Path, type_check_environment: dict[str, str], tmp_path: Path
) -> None:
    seeds = {path: content for path, content, _ in _TYPE_SEEDS.values()}
    checkout = _seeded_checkout(clean_checkout, tmp_path / "seeded", seeds)
    done = _make(checkout, "lint-types", type_check_environment)
    assert done.returncode != 0, (
        "`make lint-types` passed with a type error in every kind of file"
    )
    reported = (done.stdout + done.stderr).splitlines()
    for defect, (path, _, code) in sorted(_TYPE_SEEDS.items()):
        assert any(
            line.startswith(f"{path}:") and f"[{code}]" in line for line in reported
        ), (
            f"`make lint-types` did not report the [{code}] error seeded in {defect} "
            f"({path}):\n" + "\n".join(reported)
        )


# ---------------------------------------------------------------------------
# ruff's resolved settings, as the locked ruff reports them
# ---------------------------------------------------------------------------

# The settings that decide how long a line may be and which files ruff reads. Each has
# to be what ruff uses when it is given no configuration, so the width is not written
# into this test: ruff's own default is the expected value, and a number here could not
# drift from it.
_RUFF_DEFAULT_SETTINGS = (
    "linter.line_length",
    "linter.pycodestyle.max_line_length",
    "linter.pycodestyle.max_doc_length",
    "formatter.line_width",
    "linter.per_file_ignores",
    "linter.exclude",
    "formatter.exclude",
    "file_resolver.exclude",
    "file_resolver.extend_exclude",
    "file_resolver.force_exclude",
    "file_resolver.include",
    "file_resolver.extend_include",
    "file_resolver.respect_gitignore",
)


def _parse_ruff_settings(report: str) -> dict[str, str]:
    """The `name = value` entries of `ruff check --show-settings`, a list or map in one
    piece."""
    settings: dict[str, str] = {}
    lines = iter(report.splitlines())
    for line in lines:
        name, separator, value = line.partition(" = ")
        if not separator:
            continue
        if value in ("[", "{"):
            body = [value]
            for inner in lines:
                body.append(inner)
                if inner in ("]", "}"):
                    break
            value = "\n".join(body)
        settings[name] = value
    return settings


def _ruff_settings(
    checkout: Path, environment: dict[str, str], *flags: str
) -> dict[str, str]:
    """What the locked ruff resolves for one tracked Python file of `checkout`."""
    first_file = _tracked(checkout, "*.py")[0]
    done = subprocess.run(
        [
            *shlex.split(_assignment("PYTHON_LINT")),
            "check",
            *flags,
            "--show-settings",
            first_file,
        ],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
        env={**hermetic_git_env(os.environ), "UV_LOCKED": "1", **environment},
        timeout=_timeout(),
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return _parse_ruff_settings(done.stdout)


def test_the_settings_parser_keeps_a_list_whole_and_skips_what_is_not_a_setting() -> (
    None
):
    report = (
        'Resolved settings for: "a.py"\n\nlinter.line_length = 88\n'
        'linter.exclude = [\n\t"a",\n\t"b",\n]\nlinter.per_file_ignores = {}\n'
        'linter.aliases = {\n\t"x": "y",\n}\nformatter.line_width = 88\n'
    )
    assert _parse_ruff_settings(report) == {
        "linter.line_length": "88",
        "linter.exclude": '[\n\t"a",\n\t"b",\n]',
        "linter.per_file_ignores": "{}",
        "linter.aliases": '{\n\t"x": "y",\n}',
        "formatter.line_width": "88",
    }


@pytest.fixture(scope="module")
def project_ruff_settings(
    clean_checkout: Path, type_check_environment: dict[str, str]
) -> dict[str, str]:
    return _ruff_settings(clean_checkout, type_check_environment)


@pytest.fixture(scope="module")
def default_ruff_settings(
    clean_checkout: Path, type_check_environment: dict[str, str]
) -> dict[str, str]:
    """The same file, with every configuration file ignored: what ruff does by
    default."""
    return _ruff_settings(clean_checkout, type_check_environment, "--isolated")


@pytest.mark.parametrize("setting", _RUFF_DEFAULT_SETTINGS)
def test_ruff_resolves_its_own_default_for(
    setting: str,
    project_ruff_settings: dict[str, str],
    default_ruff_settings: dict[str, str],
) -> None:
    assert setting in default_ruff_settings, (
        f"`ruff --show-settings` no longer prints {setting}"
    )
    assert project_ruff_settings[setting] == default_ruff_settings[setting]


def test_ruff_still_enforces_the_line_length(
    project_ruff_settings: dict[str, str],
) -> None:
    assert "line-too-long (E501)" in project_ruff_settings["linter.rules.enabled"]


# ---------------------------------------------------------------------------
# The docs say so, once
# ---------------------------------------------------------------------------

_STATEMENT = "every linter runs with its rules intact"


def test_exactly_one_doc_says_every_linter_runs_with_its_rules_intact() -> None:
    saying = [
        name
        for name in _tracked(_ROOT, "*.md")
        if not (_ROOT / name).is_symlink()
        and _STATEMENT in collapse(_read(_ROOT, name)).lower()
    ]
    assert saying == ["docs/devcontainer.md"]


def test_no_doc_describes_the_old_exclusion_list() -> None:
    describing = [
        name
        for name in _tracked(_ROOT, "*.md")
        if not (_ROOT / name).is_symlink() and "LINT_EXCLUDES" in _read(_ROOT, name)
    ]
    assert describing == []
