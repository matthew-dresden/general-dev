"""A document names the profile an acting `make` command acts on, and no removed form.

Every container belongs to one profile, so the targets that act on a container
need `PROFILE=<name>`. A document that shows `make build` alone teaches a command
that fails, and a reader cannot tell a stale page from a wrong invocation. This
module reads every tracked Markdown file except the skills and the skill roster
(the skills have their own file, `tests/test_skills_profile_targets.py`) for:

- an acting `make` command that carries no `PROFILE=`. A command is the text from
  `make <target>` to the end of the inline code span it sits in, of the logical
  line of the fenced block it sits in (a trailing backslash joins the next line),
  or of the prose line it ends on. An environment prefix such as
  `PROFILE=x make build` counts, and `PROFILE_FILE=` does not;
- the profile targets, which take `PROFILE=` as well;
- the forms the profile flow removed: `CONTAINER=`, the build-time `NAME=`,
  `make rename`, `hostcreds.map.json`, `aws-profile-map.json`, `GIT_USER` and
  `GIT_USER_EMAIL`, `claude-settings`, and a bind mount of the checkout.

The fleet form of a target (`ALL=1` in place of `PROFILE=`) is written in prose,
so no command a document shows lacks the profile.

The scanner is tested on its own first, so a pass is not the scanner finding
nothing. The module reads files and runs nothing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files
from markdown_blocks import collapse

_ROOT = find_root(Path(__file__).resolve().parent)
_TIMEOUT_ENV_VAR = "DOCS_PROFILE_TARGETS_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0
_SKILLS_PREFIX = ".agents/skills/"
_SKILL_ROSTER = "docs/skills.md"

# The targets that act on one container and so need a profile (the approved plan's list).
_ACTING_TARGETS = (
    "build",
    "rebuild",
    "start",
    "stop",
    "restart",
    "clean",
    "reopen",
    "exec",
    "push-creds",
    "verify-container",
    "check",
    "up",
    "vscode-server",
    "build-no-cache",
    "rebuild-no-cache",
    "creds-init",
)
# The profile targets that name a profile too.
_PROFILE_TARGETS = ("profile-init", "profile-validate", "profile-diff")


def _documents() -> list[str]:
    """Every tracked Markdown file but the skills and the skill roster, sorted."""
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    return [
        name
        for name in tracked_files(_ROOT, "*.md", timeout=timeout)
        if not name.startswith(_SKILLS_PREFIX) and name != _SKILL_ROSTER
    ]


def _read(name: str) -> str:
    return (_ROOT / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# The scanner for a command without a profile
# ---------------------------------------------------------------------------

_FENCE = re.compile(r"^\s*(?:```|~~~)")
# An inline code span: backticks around text that may wrap onto the next line but not past a
# blank one.
_SPAN = re.compile(r"`(?:[^`\n]|\n(?!\s*\n))+`")
_MAKE_WORD = re.compile(r"\bmake\s+[a-z]")
# The `NAME=value` words a shell reads before the command, which belong to it.
_ENV_PREFIX = re.compile(r"(?:\b[A-Za-z_][A-Za-z0-9_]*=\S*\s+)*\Z")
_PROFILE_ARGUMENT = re.compile(r"(?<![A-Za-z0-9_])PROFILE=")


def carries_profile(command: str) -> bool:
    """True when `command` names its profile with a `PROFILE=` argument."""
    return _PROFILE_ARGUMENT.search(command) is not None


def _blank(text: str) -> str:
    return re.sub(r"[^\n]", " ", text)


def _acting_pattern(targets: tuple[str, ...]) -> re.Pattern[str]:
    names = "|".join(re.escape(name) for name in sorted(targets, key=len, reverse=True))
    return re.compile(rf"\bmake\s+(?:{names})(?![A-Za-z0-9*_-])")


def _fenced_lines(text: str) -> tuple[list[tuple[int, str]], str]:
    """The logical lines of the fenced blocks with their offsets, and `text` with fences blanked.

    A line ending in a backslash is joined to the next one, as a shell reads it.
    """
    commands: list[tuple[int, str]] = []
    prose: list[str] = []
    fenced = False
    pending: tuple[int, str] | None = None
    offset = 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\n")
        if _FENCE.match(body):
            fenced = not fenced
            if pending is not None:
                commands.append((pending[0], pending[1].rstrip()))
                pending = None
            prose.append(_blank(line))
        elif fenced:
            start, joined = (offset, body) if pending is None else (pending[0], pending[1] + body)
            if joined.rstrip().endswith("\\"):
                pending = (start, joined.rstrip()[:-1] + " ")
            else:
                commands.append((start, joined))
                pending = None
            prose.append(_blank(line))
        else:
            prose.append(line)
        offset += len(line)
    if pending is not None:
        commands.append((pending[0], pending[1].rstrip()))
    return commands, "".join(prose)


def _commands_in(
    unit: str, pattern: re.Pattern[str], *, to_line_end: bool
) -> list[tuple[int, str]]:
    """Each `(offset, command)` of `pattern` in `unit`, up to the next `make` or the unit's end."""
    starts = [match.start() for match in _MAKE_WORD.finditer(unit)]
    found: list[tuple[int, str]] = []
    for match in pattern.finditer(unit):
        end = min((start for start in starts if start > match.start()), default=len(unit))
        if to_line_end:
            line_end = unit.find("\n", match.end())
            end = min(end, len(unit) if line_end == -1 else line_end)
        prefix = _ENV_PREFIX.search(unit[: match.start()])
        found.append(
            (match.start(), (prefix.group(0) if prefix else "") + unit[match.start() : end])
        )
    return found


def commands_without_a_profile(text: str, targets: tuple[str, ...] = _ACTING_TARGETS) -> list[str]:
    """Each `line: command` of `text` that runs one of `targets` with no `PROFILE=`."""
    pattern = _acting_pattern(targets)
    fenced, prose = _fenced_lines(text)
    findings: list[tuple[int, str]] = []
    for start, line in fenced:
        findings.extend(
            (start, command) for _, command in _commands_in(line, pattern, to_line_end=False)
        )
    for span in _SPAN.finditer(prose):
        findings.extend(
            (span.start() + 1 + offset, command)
            for offset, command in _commands_in(span.group(0)[1:-1], pattern, to_line_end=False)
        )
    outside = _SPAN.sub(lambda match: _blank(match.group(0)), prose)
    findings.extend(_commands_in(outside, pattern, to_line_end=True))
    return [
        f"{text.count(chr(10), 0, offset) + 1}: {collapse(command)}"
        for offset, command in sorted(findings)
        if not carries_profile(command)
    ]


def test_the_scanner_flags_an_acting_command_with_no_profile_in_every_form() -> None:
    text = "Run `make build` now.\nOr make reopen in prose.\n```sh\n$ make clean\n```\n"
    assert commands_without_a_profile(text) == [
        "1: make build",
        "2: make reopen in prose.",
        "4: make clean",
    ]


def test_the_scanner_accepts_a_command_that_names_its_profile() -> None:
    text = (
        "Run `make build PROFILE=<name>` now.\n"
        "```sh\n"
        "make push-creds PROFILE=demo\n"
        "PROFILE=demo make verify-container\n"
        "```\n"
    )
    assert commands_without_a_profile(text) == []


def test_the_scanner_reads_a_command_that_wraps_over_a_line_break() -> None:
    assert commands_without_a_profile("Run `make build\nPROFILE=<name>` now.\n") == []
    assert commands_without_a_profile("Run `make\nbuild` now.\n") == ["1: make build"]


def test_the_scanner_joins_a_fenced_command_continued_with_a_backslash() -> None:
    joined = "```sh\nmake build \\\n  PROFILE=demo\n```\n"
    assert commands_without_a_profile(joined) == []
    alone = "```sh\nmake build \\\n  NO_CACHE=1\n```\n"
    assert commands_without_a_profile(alone) == ["2: make build NO_CACHE=1"]


def test_the_scanner_judges_each_command_of_a_line_alone() -> None:
    text = "```sh\nmake stop && make start PROFILE=demo\n```\n"
    assert commands_without_a_profile(text) == ["2: make stop &&"]


def test_the_scanner_does_not_count_profile_file_as_a_profile() -> None:
    assert commands_without_a_profile("`make build PROFILE_FILE=x`\n") == [
        "1: make build PROFILE_FILE=x"
    ]
    assert carries_profile("FROM_PROFILE=x") is False
    assert carries_profile("PROFILE=x") is True


@pytest.mark.parametrize(
    "text",
    [
        "Run `make profile-check PROFILE_FILE=x`.\n",
        "Run `make status` and `make list-containers`.\n",
        "Run `make buildx` or `make building`.\n",
        "Run `make clean-all` or `make start-up`.\n",
        "To make sure it works, make changes.\n",
        "```sh\nmake lint\n```\n",
    ],
    ids=["profile-check", "read-only", "longer-word", "hyphenated", "english", "other-target"],
)
def test_the_scanner_leaves_what_is_not_an_acting_command_alone(text: str) -> None:
    assert commands_without_a_profile(text) == []


@pytest.mark.parametrize("target", _ACTING_TARGETS)
def test_the_scanner_flags_each_acting_target(target: str) -> None:
    assert commands_without_a_profile(f"Run `make {target}`.\n") == [f"1: make {target}"]
    assert commands_without_a_profile(f"Run `make {target} PROFILE=x`.\n") == []


@pytest.mark.parametrize("target", _PROFILE_TARGETS)
def test_the_scanner_flags_each_profile_target_when_asked(target: str) -> None:
    text = f"Run `make {target}`.\n"
    assert commands_without_a_profile(text) == []
    assert commands_without_a_profile(text, _PROFILE_TARGETS) == [f"1: make {target}"]


def test_the_scanner_reports_the_line_of_a_command_in_a_later_block() -> None:
    text = "One.\n\n```sh\nmake exec\n```\n\nTwo `make up`.\n"
    assert commands_without_a_profile(text) == ["4: make exec", "7: make up"]


def test_the_scope_is_every_document_but_the_skills_and_the_roster() -> None:
    names = _documents()
    assert "README.md" in names and "docs/environment-setup.md" in names
    assert _SKILL_ROSTER not in names
    assert not [name for name in names if name.startswith(_SKILLS_PREFIX)]


@pytest.mark.parametrize("name", _documents())
def test_no_document_runs_an_acting_target_without_a_profile(name: str) -> None:
    found = commands_without_a_profile(_read(name))
    assert not found, f"{name} shows an acting command with no PROFILE=<name>:\n" + "\n".join(
        f"{name}:{line}" for line in found
    )


@pytest.mark.parametrize("name", _documents())
def test_no_document_runs_a_profile_target_without_a_profile(name: str) -> None:
    found = commands_without_a_profile(_read(name), _PROFILE_TARGETS)
    assert not found, f"{name} shows a profile command with no PROFILE=<name>:\n" + "\n".join(
        f"{name}:{line}" for line in found
    )


def test_the_documents_show_the_acting_commands_the_scanner_reads() -> None:
    """A scanner that found no command at all would pass on nothing."""
    carried = [
        name
        for name in _documents()
        if re.search(_acting_pattern(_ACTING_TARGETS), _read(name)) is not None
    ]
    assert len(carried) >= 5, f"only {carried} show an acting command; the scan may be stale"


# ---------------------------------------------------------------------------
# The forms the profile flow removed
# ---------------------------------------------------------------------------

_CHECKOUT = re.compile(
    r"\b(?:checkout|your mac|mac path|local folder|workspace folder|repository folder)\b",
    re.IGNORECASE,
)
_BIND_MOUNT = re.compile(r"\bbind[- ]?mount(?:s|ed|ing)?\b", re.IGNORECASE)

_REMOVED_FORMS: dict[str, re.Pattern[str]] = {
    "CONTAINER=": re.compile(r"(?<![A-Za-z0-9_])CONTAINER="),
    "the build-time NAME=": re.compile(r"(?<![A-Za-z0-9_])NAME="),
    "make rename": re.compile(r"\bmake\s+rename\b"),
    "hostcreds.map.json": re.compile(r"hostcreds\.map\.json"),
    "aws-profile-map.json": re.compile(r"aws-profile-map\.json"),
    "GIT_USER": re.compile(r"\bGIT_USER(?:_EMAIL)?\b"),
    "claude-settings": re.compile(r"claude-settings"),
}


_ITEM_START = re.compile(r"^\s*(?:[-*+]|\d+\.)\s")


def _statements(text: str) -> list[tuple[int, str]]:
    """Each `(line, statement)`: a paragraph, heading or list item (nested ones apart), one line."""
    statements: list[tuple[int, str]] = []
    current: list[str] = []
    first = 0

    def close() -> None:
        if current:
            statements.append((first, collapse(" ".join(current))))
            current.clear()

    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            close()
        elif _ITEM_START.match(line) or line.startswith("#"):
            close()
            first = number
            current.append(line)
        else:
            if not current:
                first = number
            current.append(line)
    close()
    return statements


def removed_forms(text: str) -> list[str]:
    """Each `line: form` of `text` that names an interface the profile flow removed."""
    findings: list[tuple[int, str]] = []
    for label, pattern in _REMOVED_FORMS.items():
        findings.extend(
            (text.count("\n", 0, match.start()) + 1, label) for match in pattern.finditer(text)
        )
    findings.extend(
        (number, "a bind mount of the checkout")
        for number, statement in _statements(text)
        if _BIND_MOUNT.search(statement) and _CHECKOUT.search(statement)
    )
    return [f"{number}: {label}" for number, label in sorted(findings)]


@pytest.mark.parametrize("label", list(_REMOVED_FORMS))
def test_the_form_scanner_finds_each_removed_form(label: str) -> None:
    examples = {
        "CONTAINER=": "make exec CONTAINER=x",
        "the build-time NAME=": "make build NAME=x",
        "make rename": "Run make rename now.",
        "hostcreds.map.json": "Edit hostcreds.map.json here.",
        "aws-profile-map.json": "Edit aws-profile-map.json here.",
        "GIT_USER": "Set GIT_USER_EMAIL in shell.env.",
        "claude-settings": "Edit claude-settings.json here.",
    }
    assert removed_forms("Line one.\n" + examples[label] + "\n") == [f"2: {label}"]


def test_the_form_scanner_finds_a_bind_mount_of_the_checkout() -> None:
    text = "Fine.\n\nThe checkout is bind-mounted\ninto the container.\n"
    assert removed_forms(text) == ["3: a bind mount of the checkout"]


@pytest.mark.parametrize(
    "text",
    [
        "A bind mount reports a driver name, as /etc/hosts does.\n",
        "Name=attachment.vpc-id,Values=x\n",
        "Rename the session with tm-session-rename.\n",
        "The PROFILE_NAME= variable and GD_PROFILES_DIR=x stay.\n",
    ],
    ids=["resource-monitor", "aws-filter", "tmux", "other-variables"],
)
def test_the_form_scanner_leaves_what_is_not_a_removed_form_alone(text: str) -> None:
    assert removed_forms(text) == []


@pytest.mark.parametrize("name", _documents())
def test_no_document_names_a_removed_form(name: str) -> None:
    found = removed_forms(_read(name))
    assert not found, f"{name} names a form the profile flow removed:\n" + "\n".join(
        f"{name}:{line}" for line in found
    )
