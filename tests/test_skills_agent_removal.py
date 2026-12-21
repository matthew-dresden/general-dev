"""The skills targets wire one agent, Claude Code, and nothing for the agent the container dropped.

`make skills-install`, `make skills-remove` and `make skills-list` used to wire the skill surface
of a second coding agent as well: a symlink in its user-level skill directory, a native project
scope, and a runtime incantation that embedded the configuration `.devcontainer/<agent>.json`
held. The container no longer installs that agent (`docs/adr/0005-remove-<agent>.md` says what was
removed and why), so the file the incantation read is gone and so is the surface. What stays is
what Claude Code uses: the note that it installs the released plugin, the `--plugin-dir` one-shot,
and the removal and the report of the link an earlier release made in `~/.claude/skills`.

The selector stays with its one value, so `AGENT=<removed agent>` and `AGENT=both`, which was the
default, are refused with the accepted value named instead of being ignored. The agent's name is
written in two parts here, as it is in `tests/test_agent_harness_removal.py`, so this file is not
a hit of itself.

Three properties keep the surface removed:

- the engine knows one agent, and a removed value is refused by every verb in every scope, by the
  engine and by the command line, with the accepted value named;
- the Makefile's default and the help it prints name that one value;
- no file that describes the targets names the removed agent, and every `AGENT=` a document or a
  skill writes is the one value or a placeholder.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import cache
from pathlib import Path

import pytest
from conftest import _makefile_text
from devcontainer_config import skills_install as si
from devcontainer_config.repo import find_root
from gitfixtures import init_repo, run_cli
from test_makefile_contract import _help_recipe_body

_ROOT = find_root(Path(__file__).resolve().parent)

# The removed agent's name, in two parts so this file does not name it.
_AGENT = "open" + "code"

# The values the selector took before, and takes no more.
_REMOVED_VALUES = (_AGENT, "both")

_VERBS = (si.install, si.remove, si.report)
_COMMANDS = ("skills-install", "skills-remove", "skills-list")

# The ADR that records the removal names the agent, and a link to it may too.
_ADR_LINK = f"adr/0005-remove-{_AGENT}.md"

# What describes the targets, in the engine, the documents, the skills and the tests that read
# them. The three skills and the roster document are the whole of the skills' wording; the help
# snapshot is what `make help` prints.
_SURFACE = (
    ".claude/plugins/devcontainer/scripts/devcontainer_config/skills_install.py",
    "docs/skills.md",
    ".agents/skills/gd-skills-install/SKILL.md",
    ".agents/skills/gd-skills-remove/SKILL.md",
    ".agents/skills/gd-skills-scope/SKILL.md",
    "tests/data/make-help.txt",
    "tests/test_skills_install.py",
    "tests/test_skills_targets.py",
    "tests/test_skills_coverage.py",
    "tests/test_skill_lint.py",
    "tests/test_helpline.py",
)

# Every place that writes an `AGENT=` selector for a person or an agent to run.
_SELECTOR_FILES = (
    "README.md",
    "docs/skills.md",
    "docs/environment-setup.md",
    "tests/data/make-help.txt",
    ".agents/skills/gd-help/SKILL.md",
    ".agents/skills/gd-skills-install/SKILL.md",
    ".agents/skills/gd-skills-remove/SKILL.md",
    ".agents/skills/gd-skills-scope/SKILL.md",
)
_SELECTOR = re.compile(r"AGENT=([A-Za-z<>|_-]+)")
_SELECTOR_VALUES = frozenset({si.AGENT_CLAUDE, "<agent>"})


@cache
def _text(relative: str) -> str:
    return (_ROOT / relative).read_text(encoding="utf-8")


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A synthetic checkout with a skills home and the released plugin's root manifest."""
    root = tmp_path / "checkout"
    skill = root / ".agents" / "skills" / "gd-sample"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text("# sample\n", encoding="utf-8")
    manifest = root / si.PLUGIN_MANIFEST_RELATIVE
    manifest.parent.mkdir()
    manifest.write_text("{}", encoding="utf-8")
    return root


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir()
    return path


def test_claude_code_is_the_one_agent() -> None:
    assert si.AGENT_CLAUDE == "claude"
    assert si.AGENTS == (si.AGENT_CLAUDE,)
    assert si.AGENT_CHOICES == (si.AGENT_CLAUDE,)


@pytest.mark.parametrize(
    "name",
    [
        f"AGENT_{_AGENT.upper()}",
        "AGENT_BOTH",
        f"{_AGENT}_runtime_incantation",
        f"{_AGENT.upper()}_PROJECT_CONFIG_RELATIVE",
        "_install_global",
        "_create_symlink",
    ],
)
def test_the_engine_defines_nothing_for_the_removed_agent(name: str) -> None:
    assert not hasattr(si, name), f"skills_install still defines {name}"


@pytest.mark.parametrize("scope", si.SCOPES)
@pytest.mark.parametrize("verb", _VERBS)
@pytest.mark.parametrize("value", _REMOVED_VALUES)
def test_every_verb_refuses_a_removed_agent_in_every_scope_and_names_the_accepted_one(
    checkout: Path,
    home: Path,
    verb: Callable[[Path, Path, str, str], list[str]],
    value: str,
    scope: str,
) -> None:
    with pytest.raises(si.SkillsInstallError) as exc_info:
        verb(checkout, home, value, scope)
    message = str(exc_info.value)
    assert f"unknown agent {value!r}" in message
    assert f"Valid values: {si.AGENT_CLAUDE}." in message
    assert list(home.rglob("*")) == [], "a refused agent must not write anything under the home"


def test_the_removed_agent_has_no_skill_directory() -> None:
    home = Path("home")
    with pytest.raises(si.SkillsInstallError) as exc_info:
        si.global_skills_dir(home, _AGENT)
    assert _AGENT in str(exc_info.value)


@pytest.mark.parametrize("scope", [si.SCOPE_GLOBAL, si.SCOPE_PROJECT])
def test_installing_for_claude_code_writes_nothing_and_points_at_the_released_plugin(
    checkout: Path, home: Path, scope: str
) -> None:
    messages = si.install(checkout, home, si.AGENT_CLAUDE, scope)
    assert len(messages) == 1
    assert messages[0].startswith(f"{si.AGENT_CLAUDE} {scope}: not wired by this repository")
    assert si.RELEASED_PLUGIN_DOCS in messages[0]
    assert list(home.rglob("*")) == [], "no scope wires a link for Claude Code"


def test_the_runtime_scope_prints_the_one_claude_code_incantation_and_nothing_else(
    checkout: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(si, "_read_claude_help", lambda: f"  {si.CLAUDE_PLUGIN_DIR_FLAG} <path>")
    messages = si.install(checkout, home, si.AGENT_CLAUDE, si.SCOPE_RUNTIME)
    assert len(messages) == 1
    assert f"claude {si.CLAUDE_PLUGIN_DIR_FLAG}" in messages[0]
    assert list(home.rglob("*")) == []


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize("value", _REMOVED_VALUES)
def test_the_command_line_refuses_a_removed_agent_as_a_usage_error(
    command: str,
    value: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    root = tmp_path / "checkout"
    root.mkdir()
    init_repo(root)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    code = run_cli(monkeypatch, root, [command, "--agent", value, "--scope", si.SCOPE_PROJECT])
    assert code == 2
    error = capsys.readouterr().err
    assert "invalid choice" in error
    assert repr(value) in error
    assert si.AGENT_CLAUDE in error


def test_the_command_line_acts_on_claude_code_alone_when_no_agent_is_given(
    checkout: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    init_repo(checkout)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    code = run_cli(monkeypatch, checkout, ["skills-list", "--scope", si.SCOPE_PROJECT])
    assert code == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1
    assert lines[0].startswith(f"{si.AGENT_CLAUDE} {si.SCOPE_PROJECT}:")


def test_the_makefile_defaults_the_agent_to_claude_code() -> None:
    match = re.search(r"^AGENT \?= (\S+)$", _makefile_text(), re.MULTILINE)
    assert match is not None, "the Makefile declares no `AGENT ?=` default"
    assert match.group(1) == si.AGENT_CLAUDE


@pytest.mark.parametrize("target", ("skills-install", "skills-remove", "skills-list"))
def test_the_help_row_of_a_skills_target_names_claude_code_as_the_one_agent(target: str) -> None:
    help_recipe = _help_recipe_body(_makefile_text())
    row = next(line for line in help_recipe.splitlines() if f'"make {target}"' in line)
    assert f"AGENT={si.AGENT_CLAUDE} " in row, f"the row of {target} does not name AGENT=claude"
    assert "|" not in row.split("AGENT=", 1)[1].split("SCOPE=", 1)[0]


@pytest.mark.parametrize("relative", _SURFACE)
def test_no_file_that_describes_the_skills_targets_names_the_removed_agent(relative: str) -> None:
    assert _AGENT not in _text(relative).lower(), f"{relative} still names {_AGENT}"


def test_no_line_of_the_readme_names_the_removed_agent_except_a_link_to_its_adr() -> None:
    lines = [
        line
        for line in _text("README.md").splitlines()
        if _AGENT in line.lower() and _ADR_LINK not in line
    ]
    assert lines == [], f"README.md still names {_AGENT}: {lines}"


@pytest.mark.parametrize("relative", _SELECTOR_FILES)
def test_every_agent_selector_a_document_or_a_skill_writes_is_the_one_value(
    relative: str,
) -> None:
    written = set(_SELECTOR.findall(_text(relative)))
    assert written <= _SELECTOR_VALUES, f"{relative} writes AGENT={sorted(written)}"
