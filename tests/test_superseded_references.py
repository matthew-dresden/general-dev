"""No interface the profile build superseded is named in a tracked file, and none comes
back.

A container belongs to a profile, which holds the git identity, the AWS profiles, the
secrets and the Claude provider that the `CONTAINER=` selector, the profile map, the
hostcreds manifest, the identity variables and the settings file used to carry. Removing
an interface does not keep it removed: a later change can bring a name back, in a
script, a document, a skill or a test, and nothing then fails until someone runs the old
command.

This module scans every file `git ls-files` lists, and every path it lists, for each
term in `tests/data/superseded-references.txt`, except itself and that data file. There
is one carve-out, and it is one file for the terms in `_LEGACY_TERMS`:
`devcontainer_config/legacy.py`, the registry of what an earlier release published and
kept, may spell those terms, because removing them, and naming what it left behind,
cannot be written without their names. No other file may, a test included: a test that
must assert a removal reads the term through `tests/superseded_terms.py`, or reads a
legacy name from the registry, and spells none of it, as `tests/test_ssh_removal.py`
does with its own list.

The terms are data, so adding one is an edit to the file and no edit here. An entry
whose word survives in something else (the schema of a profile, a local variable of the
clone credential) is a regex tied to the one superseded form, and it carries a line it
must find and a line it must leave alone, which the cases below check for every entry,
so a regex cannot widen to a survivor or narrow past what it names without failing here.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Iterable
from functools import cache
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from devcontainer_config.repo import find_root
from gd_kit.executables import resolve_executable
from superseded_terms import (
    COMMAND,
    IDENTIFIER,
    PATTERN,
    Term,
    assigned_variable,
    hits_in,
    load_terms,
    made_target,
    parse_terms,
    term_named,
    terms_of,
)

_ROOT = find_root(Path(__file__).resolve().parent)
_SELF = "tests/test_superseded_references.py"
_DATA = "tests/data/superseded-references.txt"
_TIMEOUT_ENV_VAR = "SUPERSEDED_REFERENCES_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 30.0

# The one carve-out: the file that may spell the terms, and which terms. It is the
# registry of what earlier releases published to each engine store and kept in a
# checkout, whose removal and whose naming need the names. A term joins the set only
# when that registry names it, and no file joins it.
_LEGACY_MODULE = ".claude/plugins/devcontainer/scripts/devcontainer_config/legacy.py"
_LEGACY_TERMS = frozenset(
    {"aws-profile-map-file", "profile-map-secret", "hostcreds-map-file"}
)

# A scan that read next to nothing would pass on nothing, so the number of files it must
# have read is a floor well under what the repository holds.
_FLOOR_OF_FILES_READ = 100


@cache
def _tracked_paths() -> tuple[str, ...]:
    timeout = read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS)
    done = subprocess.run(
        [resolve_executable("git"), "ls-files", "-z"],
        cwd=_ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=timeout,
    )
    return tuple(name for name in done.stdout.split("\0") if name)


@cache
def _scanned_texts() -> tuple[tuple[str, str], ...]:
    """The `(path, text)` of every tracked text file but this module and its data file.

    A file that is not UTF-8 text (an image, a font) holds no name to find, and a
    symlink or a submodule is not a file of this repository, so each is passed over.
    """
    texts: list[tuple[str, str]] = []
    for name in _tracked_paths():
        if name in {_SELF, _DATA}:
            continue
        path = _ROOT / name
        if path.is_symlink() or not path.is_file():
            continue
        try:
            texts.append((name, path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    return tuple(texts)


def _is_carved_out(path: str, term: str) -> bool:
    """True when `path` may hold `term`: the legacy registry, for the terms it names."""
    return path == _LEGACY_MODULE and term in _LEGACY_TERMS


def _hits_by_term_in(
    texts: Iterable[tuple[str, str]],
) -> dict[str, tuple[str, ...]]:
    """For each term, each `path:line: term: text` of a file in `texts` that holds it,
    the carve-out aside."""
    found: dict[str, list[str]] = {term.name: [] for term in load_terms()}
    for name, text in texts:
        for hit in hits_in(text):
            if not _is_carved_out(name, hit.term):
                found[hit.term].append(f"{name}:{hit}")
    return {term: tuple(lines) for term, lines in found.items()}


@cache
def _hits_by_term() -> dict[str, tuple[str, ...]]:
    """For each term, each `path:line: term: text` of a tracked file that holds it."""
    return _hits_by_term_in(_scanned_texts())


@pytest.mark.parametrize(
    "term", load_terms(), ids=lambda term: f"{term.kind}:{term.name}"
)
def test_no_superseded_interface_remains_in_a_tracked_file(term: Term) -> None:
    hits = _hits_by_term()[term.name]

    assert not hits, (
        f"{len(hits)} line(s) name {term.name}, an interface the profile build "
        "superseded. Remove each reference, or reword it as what replaced it. A test "
        "that must assert the removal reads the term from "
        "tests/data/superseded-references.txt through "
        "tests/superseded_terms.py and does not spell it:\n" + "\n".join(hits)
    )


def test_no_tracked_path_names_a_superseded_interface() -> None:
    offenders = [
        f"{name}: {term.name}"
        for name in _tracked_paths()
        for term in load_terms()
        if term.holds(name)
    ]

    assert not offenders, "a file is named for a superseded interface:\n" + "\n".join(
        offenders
    )


def test_the_scan_reads_the_repository_and_not_nothing() -> None:
    names = {name for name, _ in _scanned_texts()}

    assert len(names) >= _FLOOR_OF_FILES_READ, f"only {len(names)} files were read"
    assert {_SELF, _DATA} <= set(_tracked_paths()), (
        "the scan excludes a file that is not there"
    )
    assert not {_SELF, _DATA} & names, "the scan reads the two files it must leave out"
    assert ".devcontainer/remote-docker/container.sh" in names
    assert "Makefile" in names


# ---------------------------------------------------------------------------
# The one carve-out: a file and two terms, and nothing wider
# ---------------------------------------------------------------------------


def test_the_legacy_registry_is_tracked_and_spells_exactly_the_terms_carved_out() -> (
    None
):
    assert _LEGACY_MODULE in _tracked_paths(), (
        f"{_LEGACY_MODULE} is not tracked, so the carve-out names a file that is not "
        "there"
    )
    text = (_ROOT / _LEGACY_MODULE).read_text(encoding="utf-8")

    spelled = {hit.term for hit in hits_in(text)}

    assert spelled == _LEGACY_TERMS, (
        "the registry must spell every term the carve-out covers, and no other: "
        f"spelled {sorted(spelled)}, carved out {sorted(_LEGACY_TERMS)}"
    )


@pytest.mark.parametrize("term", sorted(_LEGACY_TERMS))
def test_a_carved_out_name_is_no_hit_in_the_registry_and_a_hit_in_every_other_file(
    term: str,
) -> None:
    line = term_named(term).superseded + "\n"

    in_the_registry = _hits_by_term_in([(_LEGACY_MODULE, line)])
    elsewhere = _hits_by_term_in(
        [("tests/test_something.py", line), ("docs/something.md", line)]
    )

    assert in_the_registry[term] == ()
    assert [hit.split(":", 1)[0] for hit in elsewhere[term]] == [
        "tests/test_something.py",
        "docs/something.md",
    ]


@pytest.mark.parametrize(
    "path",
    [
        "tests/test_legacy_entries.py",
        "packages/gd-kit/src/gd_kit/legacy.py",
        f"{_LEGACY_MODULE}.bak",
        f"x/{_LEGACY_MODULE}",
        "legacy.py",
    ],
)
def test_a_file_that_only_resembles_the_registry_is_not_carved_out(path: str) -> None:
    for term in sorted(_LEGACY_TERMS):
        assert not _is_carved_out(path, term)


def test_the_registry_may_not_spell_a_term_the_carve_out_does_not_cover() -> None:
    uncovered = [term for term in load_terms() if term.name not in _LEGACY_TERMS]

    assert uncovered, "every term is carved out, so nothing is left to refuse"
    for term in uncovered:
        found = _hits_by_term_in([(_LEGACY_MODULE, term.superseded + "\n")])
        assert found[term.name], f"the registry may spell {term.name}"


# ---------------------------------------------------------------------------
# The list, as data: each entry proves what it finds and what it leaves alone
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "term", load_terms(), ids=lambda term: f"{term.kind}:{term.name}"
)
def test_an_entry_finds_the_line_it_names_and_leaves_its_replacement_alone(
    term: Term,
) -> None:
    assert term.lines_in(term.superseded + "\n") == [(1, term.superseded.strip())], (
        f"{term.name} does not find the line it was written for"
    )
    assert term.lines_in(term.current + "\n") == [], (
        f"{term.name} finds what replaced it"
    )


@pytest.mark.parametrize(
    "term", load_terms(), ids=lambda term: f"{term.kind}:{term.name}"
)
def test_a_superseded_line_is_found_by_its_own_entry_and_by_no_other(
    term: Term,
) -> None:
    found_by = [hit.term for hit in hits_in(term.superseded + "\n")]
    replacement_found_by = [hit.term for hit in hits_in(term.current + "\n")]

    assert found_by == [term.name]
    assert replacement_found_by == []


def test_every_entry_has_its_own_name_and_every_kind_is_listed() -> None:
    names = [term.name for term in load_terms()]

    assert len(names) == len(set(names))
    assert {term.kind for term in load_terms()} == {IDENTIFIER, COMMAND, PATTERN}


# What an entry's regex lists, read from the regex text and not by running it. A token
# is an escape (`\t`, `\$`, one character) or a character class `[...]`, and a range
# inside a class is `a-z`.
_TOKEN = re.compile(r"\\.|\[(\^?)((?:\\.|[^\]\\])*)\]")
_ESCAPE = re.compile(r"\\.")
_RANGE = re.compile(r"(?:\\.|[^\\])-(?:\\.|[^\\])")


def _alternatives_in(regex: str) -> bool:
    """True when `regex` has a bar outside every class and escape: a regex of
    alternatives."""
    return "|" in _TOKEN.sub("", regex)


def _forms_listed_by_classes(regex: str) -> list[str]:
    """Each class of `regex` that lists more than one literal character, as it is
    written.

    A class of ranges, escapes and spaces (`[A-Za-z0-9_]`, a space and a tab) names a
    kind of character and not a form, and neither does a negated one. A class that lists
    punctuation, such as the brace and the colon that may follow a variable name, or a
    pair of quotes, lists one form for each.
    """
    crowded: list[str] = []
    for token in _TOKEN.finditer(regex):
        if not token.group(0).startswith("[") or token.group(1):
            continue
        body = token.group(2)
        literal = "".join(_ESCAPE.sub("", _RANGE.sub("", body)).split())
        if len(literal) > 1:
            crowded.append(f"[{body}]")
    return crowded


@pytest.mark.parametrize("term", terms_of(PATTERN), ids=lambda term: term.name)
def test_a_pattern_holds_one_form(term: Term) -> None:
    """A regex of alternatives is proven by one line, so each form is an entry of its
    own."""
    regex = term.pattern.pattern

    assert not _alternatives_in(regex), (
        f"{term.name} is a regex of alternatives, and one proof line cannot show that "
        "dropping one of them fails. Give each alternative an entry of its own, with "
        "its own proof line."
    )
    crowded = _forms_listed_by_classes(regex)
    assert not crowded, (
        f"{term.name} lists several forms in a character class ({', '.join(crowded)}). "
        "Give each form an entry of its own, with its own proof line."
    )


@pytest.mark.parametrize(
    ("regex", "alternatives", "crowded"),
    [
        pytest.param(r"a|b", True, [], id="a bare alternation"),
        pytest.param(r"(?:s|ed|ing)?", True, [], id="a group of alternatives"),
        pytest.param(r"a\|b", False, [], id="an escaped bar is a character"),
        pytest.param(
            r"x[a|b]", False, ["[a|b]"], id="a bar in a class is a form of its own"
        ),
        pytest.param(r"\$\{X[:}-]", False, ["[:}-]"], id="three punctuation forms"),
        pytest.param(r"""["']x""", False, ["""["']"""], id="two quotes"),
        pytest.param(r"(?<![A-Za-z0-9_])x", False, [], id="ranges and one underscore"),
        pytest.param(
            r"[ \t]x[- ]y[a-z-]z", False, [], id="spaces, escapes and one hyphen"
        ),
        pytest.param(
            r"x[^.]{0,80}?y", False, [], id="a negated class is a kind of character"
        ),
    ],
)
def test_the_one_form_check_reads_a_regex_as_the_header_describes(
    regex: str, alternatives: bool, crowded: list[str]
) -> None:
    assert _alternatives_in(regex) is alternatives
    assert _forms_listed_by_classes(regex) == crowded


def test_the_make_variable_form_of_the_selector_is_found() -> None:
    """Make expands `$(NAME)` as the shell expands `${NAME}`, and a Makefile reads
    either way."""
    variable = assigned_variable("container-selector")
    planted = f'if [ -n "$({variable})" ]; then echo x; fi\n'

    assert hits_in(planted) != [], (
        "no entry finds the selector written as a make variable"
    )


def test_a_whole_name_is_not_found_inside_a_longer_one() -> None:
    term = next(term for term in load_terms() if term.kind == IDENTIFIER)
    name = term.name

    assert hits_in(f"x {name} y\n", [term]) != []
    assert hits_in(f"ENGINE_{name}\n", [term]) == []
    assert hits_in(f"{name}_FOR_THE_ENGINE\n", [term]) == []
    assert hits_in(f"({name})\n", [term]) != []


def test_a_command_name_is_one_word_with_its_hyphens() -> None:
    command = next(term for term in load_terms() if term.kind == COMMAND)

    assert hits_in(f"run {command.name}\n", [command]) != []
    assert hits_in(f"run {command.name}-and-more\n", [command]) == []
    assert hits_in(f"run more-{command.name}\n", [command]) == []


def test_a_term_is_found_by_its_name_and_a_name_that_is_not_listed_is_a_key_error() -> (
    None
):
    first = load_terms()[0]

    assert term_named(first.name) is first
    with pytest.raises(KeyError, match="lists no term named no-such-term"):
        term_named("no-such-term")


def test_the_variable_an_assignment_form_sets_is_read_from_its_entry() -> None:
    term = term_named("container-selector")

    variable = assigned_variable(term.name)

    assert f"{variable}=" in term.superseded
    assert variable.isupper() and variable.isidentifier()
    with pytest.raises(ValueError, match="assigns no variable"):
        assigned_variable(next(t for t in load_terms() if t.kind == IDENTIFIER).name)


def test_the_target_a_make_form_runs_is_read_from_its_entry() -> None:
    term = term_named("container-selector")

    target = made_target(term.name)

    assert f"make {target} " in term.superseded
    assert target.isidentifier() or target.replace("-", "_").isidentifier()
    with pytest.raises(ValueError, match="runs no make target"):
        made_target(next(t for t in load_terms() if t.kind == IDENTIFIER).name)
    with pytest.raises(KeyError):
        made_target("no-such-term")


def test_the_scan_finds_a_reference_planted_in_a_text() -> None:
    term = load_terms()[0]
    planted = f"fine line\n{term.superseded}\nfine line\n"

    found = hits_in(planted, [term])

    assert [(hit.line, hit.term) for hit in found] == [(2, term.name)]


def test_a_term_that_reaches_across_lines_reports_the_line_it_starts_on() -> None:
    term = term_named("the-checkout-then-bind-mount")

    found = hits_in("fine\n\nthe checkout is\nbind-mounted here\n", [term])

    assert [hit.line for hit in found] == [3]


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "lists no term"),
        ("# only a comment\n\n", "lists no term"),
        ("verb\tNAME\n", "is not one of"),
        ("identifier\n", "has 2 tab-separated fields, found 1"),
        ("identifier\tA\tB\n", "has 2 tab-separated fields, found 3"),
        ("pattern\tlabel\t[\tbad\tgood\n", "does not compile"),
        ("pattern\tlabel\tx\tonly\n", "has 5 tab-separated fields, found 4"),
        ("identifier\tTWICE\nidentifier\tTWICE\n", "is listed twice"),
    ],
)
def test_a_line_the_list_cannot_read_stops_the_scan_naming_the_line(
    text: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        parse_terms(text, source="fixture")


def test_an_error_names_the_line_it_is_on() -> None:
    with pytest.raises(ValueError, match=r"fixture:3: "):
        parse_terms("# one\nidentifier\tFINE\nverb\tNAME\n", source="fixture")
