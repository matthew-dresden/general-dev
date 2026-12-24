"""Text a person reads never names an acting make target without the profile it acts on.

A container belongs to a profile, so every target of `acting_targets.ACTING_TARGETS`
refuses to run without `PROFILE=<name>` (or `ALL=1` for the fleet form). A message, a
docstring or an example that tells a person to run one bare sends them to a command that
fails. Three judges found that defect by hand in three different kinds of text, and this
file finds it in all of them, so the next one fails here before anyone reads it:

- Python: every string literal, docstring and comment of every module of
  `devcontainer_config`, read from the syntax tree and the token stream. A module, class
  or function docstring is a string literal of the tree, so it is read with the rest.
- Shell: every line of `.devcontainer/**/*.sh` that is not a comment, which holds each
  `echo`, `printf` and `rd_*` message, wherever it wraps. A comment of a script is a
  note to its author and is left out.
- The Makefile: every line that prints (`printf`, `echo`, `$(error)`, `$(warning)`,
  `$(info)`) and is not a comment. A help row names its target in a quoted cell and says
  `PROFILE=<name>` further along in its description, which `tests/test_help_snapshot.py`
  checks, so it is not read here.
- Every tracked `*.example` file, whole, comments included, because a person reads the
  whole of what the example tells them to do, and `pyproject.toml`, whole, because its
  comments tell a developer how the package is reached.

No literal is exempt: every target in `ACTING_TARGETS` takes `PROFILE`, so there is no
target that a message may name without one. The cases at the end plant a bare mention in
each kind of text, for every acting target, and check the reader finds it and finds a
named one clean, so a reader that stopped looking would fail here and not pass on an
empty result.
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

import pytest
from acting_targets import ACTING_TARGETS, commands
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gitfixtures import tracked_files

_ROOT = find_root(Path(__file__).resolve().parent)
_TIMEOUT_ENV_VAR = "MESSAGES_NAME_THE_PROFILE_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

_PACKAGE_GLOB = ".claude/plugins/devcontainer/scripts/devcontainer_config/*.py"
_SHELL_GLOBS = (".devcontainer/*.sh",)
_WHOLE_GLOBS = ("*.example", "pyproject.toml")

# What the text of a formatted value stands for when a message is read without running
# it.
HOLE = "{}"

# A Makefile line that prints: the shell's own printing, or make's.
_PRINTS = re.compile(r"\b(?:printf|echo)\b|\$\((?:error|warning|info)\b")

Text = tuple[int, str]


def _tracked(*pathspec: str) -> list[str]:
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    return tracked_files(_ROOT, *pathspec, timeout=timeout)


def _read(relative: str) -> str:
    return (_ROOT / relative).read_text(encoding="utf-8")


def python_texts(source: str) -> Iterator[Text]:
    """Every literal and every comment of `source`, as the `(line, text)` a reader sees.

    An f-string is its constant parts with a hole for each value, and a literal written
    as several adjacent strings is one text, because the syntax tree joins them as the
    language does. A docstring is a literal of the tree, so a module, class or function
    docstring comes with them.
    """
    tree = ast.parse(source)
    parts = {
        id(part)
        for node in ast.walk(tree)
        if isinstance(node, ast.JoinedStr)
        for part in node.values
    }
    for node in ast.walk(tree):
        if id(node) in parts:
            continue
        if isinstance(node, ast.JoinedStr):
            yield (
                node.lineno,
                "".join(
                    str(part.value) if isinstance(part, ast.Constant) else HOLE
                    for part in node.values
                ),
            )
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.lineno, node.value
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type == tokenize.COMMENT:
            yield token.start[0], token.string


def _keeping(source: str, keep: Callable[[str], bool]) -> str:
    """`source` with each line `keep` rejects blanked, so a line number still means its
    line."""
    return "\n".join(line if keep(line) else "" for line in source.splitlines())


def shell_text(source: str) -> str:
    """The lines of a shell script that are not comments: the commands and what they
    print."""
    return _keeping(source, lambda line: not line.lstrip().startswith("#"))


def makefile_text(source: str) -> str:
    """The lines of a Makefile that print, and are not comments."""
    return _keeping(
        source,
        lambda line: (
            not line.lstrip().startswith("#") and _PRINTS.search(line) is not None
        ),
    )


def whole_text(source: str) -> str:
    """A file whole: a comment of an example or of the project file is read by whoever
    opens it."""
    return source


def bare_in_texts(texts: Iterable[Text]) -> list[str]:
    """`line: command` for each acting target the texts name with no profile and no
    fleet."""
    return [
        f"{line + command.line - 1}: {command.text}"
        for line, text in texts
        for command in commands(text)
        if not command.selects_a_container
    ]


def bare_in_text(text: str) -> list[str]:
    return bare_in_texts([(1, text)])


def _bare_in_files(
    relative_paths: list[str], reader: Callable[[str], str]
) -> list[str]:
    assert relative_paths, "the scan found no file to read, so it would pass on nothing"
    return [
        f"{relative}:{finding}"
        for relative in relative_paths
        for finding in bare_in_text(reader(_read(relative)))
    ]


def _python_findings(relative: str) -> list[str]:
    return [
        f"{relative}:{found}" for found in bare_in_texts(python_texts(_read(relative)))
    ]


def _report(kind: str, findings: list[str]) -> str:
    return f"{kind} names an acting make target with no PROFILE=<name>:\n" + "\n".join(
        findings
    )


def test_no_python_text_names_an_acting_target_without_a_profile() -> None:
    modules = _tracked(_PACKAGE_GLOB)
    assert modules, "the scan found no module to read, so it would pass on nothing"

    bare = [found for relative in modules for found in _python_findings(relative)]

    assert not bare, _report(
        "a literal, docstring or comment of devcontainer_config", bare
    )


def test_no_shell_text_names_an_acting_target_without_a_profile() -> None:
    bare = _bare_in_files(_tracked(*_SHELL_GLOBS), shell_text)

    assert not bare, _report("a line of a devcontainer script", bare)


def test_no_makefile_message_names_an_acting_target_without_a_profile() -> None:
    bare = _bare_in_files(["Makefile"], makefile_text)

    assert not bare, _report("a printing line of the Makefile", bare)


def test_no_example_or_project_file_names_an_acting_target_without_a_profile() -> None:
    bare = _bare_in_files(_tracked(*_WHOLE_GLOBS), whole_text)

    assert not bare, _report("an example file or the project file", bare)


# The cases below hold the readers to account: each plants a bare mention in a text of
# its kind.


def _bare(target: str) -> str:
    return f"then run make {target} to finish"


def _named(target: str) -> str:
    return f"then run make {target} PROFILE=<name> to finish"


@pytest.mark.parametrize("target", ACTING_TARGETS)
@pytest.mark.parametrize(
    ("kind", "reader", "wrap"),
    [
        pytest.param(
            "python literal", lambda s: bare_in_texts(python_texts(s)), "MSG = {!r}"
        ),
        pytest.param(
            "python docstring",
            lambda s: bare_in_texts(python_texts(s)),
            'def f() -> None:\n    """{}"""',
        ),
        pytest.param(
            "python comment", lambda s: bare_in_texts(python_texts(s)), "# {}"
        ),
        pytest.param(
            "shell echo", lambda s: bare_in_text(shell_text(s)), 'echo "{}" >&2'
        ),
        pytest.param(
            "shell function message",
            lambda s: bare_in_text(shell_text(s)),
            'rd_fail "stopped" \\\n  "{}"',
        ),
        pytest.param(
            "makefile printf",
            lambda s: bare_in_text(makefile_text(s)),
            "\t@printf '{}\\n' >&2",
        ),
        pytest.param(
            "makefile error", lambda s: bare_in_text(makefile_text(s)), "$(error {})"
        ),
        pytest.param(
            "example or project comment", lambda s: bare_in_text(whole_text(s)), "# {}"
        ),
        pytest.param(
            "example or project value",
            lambda s: bare_in_text(whole_text(s)),
            "KEY='{}'",
        ),
    ],
)
def test_a_bare_mention_is_found_and_a_named_one_is_not(
    target: str, kind: str, reader: Callable[[str], list[str]], wrap: str
) -> None:
    bare = reader(wrap.format(_bare(target)))
    named = reader(wrap.format(_named(target)))

    assert len(bare) == 1, f"{kind}: a bare `make {target}` was not found: {bare}"
    assert f"make {target}" in bare[0], bare
    assert named == [], f"{kind}: a named `make {target}` was reported: {named}"


@pytest.mark.parametrize(
    ("reader", "text"),
    [
        pytest.param(
            lambda s: bare_in_text(shell_text(s)),
            "# make build is run by a person",
            id="shell",
        ),
        pytest.param(
            lambda s: bare_in_text(makefile_text(s)),
            "# make build is run by a person",
            id="makefile comment",
        ),
        pytest.param(
            lambda s: bare_in_text(makefile_text(s)),
            '\trow "make build" "both" "Create it. PROFILE=<name>"; \\',
            id="makefile help row",
        ),
    ],
)
def test_a_note_to_the_author_is_not_a_message(
    reader: Callable[[str], list[str]], text: str
) -> None:
    assert reader(text) == []


def test_the_fleet_form_names_no_profile_and_is_not_bare() -> None:
    assert bare_in_text("run make clean ALL=1 CONFIRM=destroy to remove them all") == []


def test_a_finding_names_the_line_of_the_text_it_is_in() -> None:
    source = 'x = 1\ny = "fine"\nMSG = "run make push-creds again"\n'

    assert bare_in_texts(python_texts(source)) == ["3: make push-creds"]
    assert bare_in_text(shell_text("true\n# note\necho make push-creds\n")) == [
        "3: make push-creds"
    ]
