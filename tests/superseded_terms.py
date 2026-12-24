"""The interfaces the profile build superseded, read from the one file that names them.

`tests/data/superseded-references.txt` lists them. A test that asserts a removal reads
that list through this module and spells none of the terms itself, because a test that
names a removed interface is an occurrence of it, which is what the repository-wide scan
in `tests/test_superseded_references.py` fails on. The precedent is
`conftest._removed_identifiers` over `tests/data/removed-ssh-tokens.txt`.

An entry is an `identifier`, a `command` or a `pattern` (the file's own header says what
each is). Every entry becomes a `Term`: a name, a compiled regex, a line the regex must
find and a line it must leave alone. An `identifier` and a `command` are found as whole
names, so a longer name that holds one of them as a part (the engine manifest's filename
constant holds the name of a removed manifest constant) is not a hit; their two lines
are made from the name.

Reading the file fails on a line it cannot read, naming the line, and on an empty list,
so a scan over the terms cannot pass because it read none.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

DATA_FILE = Path(__file__).resolve().parent / "data" / "superseded-references.txt"

IDENTIFIER = "identifier"
COMMAND = "command"
PATTERN = "pattern"

# What may stand beside a whole name: an identifier ends at a character that is not part
# of a word, and a command name, which holds hyphens, ends at one that is not part of a
# hyphenated word.
_WORD = "A-Za-z0-9_"
_FIELDS = {IDENTIFIER: 2, COMMAND: 2, PATTERN: 5}


@dataclass(frozen=True)
class Term:
    """One superseded interface, and the proof that its regex means what it says."""

    kind: str
    name: str
    pattern: re.Pattern[str]
    # A line the pattern must find, and a line the replacement may hold that it must
    # leave alone.
    superseded: str
    current: str

    def lines_in(self, text: str) -> list[tuple[int, str]]:
        """Each `(line number, line)` of `text` that holds the term, once per line."""
        found: dict[int, str] = {}
        lines = text.splitlines()
        for match in self.pattern.finditer(text):
            number = text.count("\n", 0, match.start()) + 1
            found.setdefault(
                number, lines[number - 1].strip() if number <= len(lines) else ""
            )
        return sorted(found.items())

    def holds(self, text: str) -> bool:
        return self.pattern.search(text) is not None


@dataclass(frozen=True)
class Hit:
    """A line of a text that holds a term."""

    term: str
    line: int
    text: str

    def __str__(self) -> str:
        return f"{self.line}: {self.term}: {self.text}"


def _whole_name(name: str, *, kind: str) -> Term:
    word = _WORD + ("-" if kind == COMMAND else "")
    pattern = re.compile(rf"(?<![{word}]){re.escape(name)}(?![{word}])")
    separator = "-" if kind == COMMAND else "_"
    return Term(kind, name, pattern, name, f"{name}{separator}kept")


def parse_terms(text: str, *, source: str = "the list") -> tuple[Term, ...]:
    """The terms `text` lists.

    Raises:
        ValueError: a line has an unknown kind or the wrong number of fields, a regex
            does not compile, a name is listed twice, or no term is listed. The message
            names the line.
    """
    terms: list[Term] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if not line.strip() or line.startswith("#"):
            continue
        where = f"{source}:{number}"
        fields = line.split("\t")
        kind = fields[0]
        if kind not in _FIELDS:
            raise ValueError(f"{where}: {kind!r} is not one of {sorted(_FIELDS)}")
        if len(fields) != _FIELDS[kind]:
            raise ValueError(
                f"{where}: a {kind} entry has {_FIELDS[kind]} tab-separated fields, "
                f"found {len(fields)}"
            )
        if kind == PATTERN:
            _, name, regex, superseded, current = fields
            try:
                compiled = re.compile(regex)
            except re.error as error:
                raise ValueError(
                    f"{where}: the regex of {name} does not compile: {error}"
                ) from error
            term = Term(kind, name, compiled, superseded, current)
        else:
            term = _whole_name(fields[1], kind=kind)
        if any(earlier.name == term.name for earlier in terms):
            raise ValueError(f"{where}: {term.name} is listed twice")
        terms.append(term)
    if not terms:
        raise ValueError(f"{source} lists no term; a scan over it would check nothing")
    return tuple(terms)


@cache
def load_terms() -> tuple[Term, ...]:
    """Every term in `tests/data/superseded-references.txt`, in the order the file lists
    them."""
    return parse_terms(DATA_FILE.read_text(encoding="utf-8"), source=str(DATA_FILE))


def terms_of(kind: str) -> tuple[Term, ...]:
    """The terms of one kind, in the order the file lists them."""
    return tuple(term for term in load_terms() if term.kind == kind)


def identifiers() -> tuple[str, ...]:
    """The names of the identifier entries: what a module or a script must no longer
    define."""
    return tuple(term.name for term in terms_of(IDENTIFIER))


def commands() -> tuple[str, ...]:
    """The names of the command entries: the subcommands the CLI must refuse."""
    return tuple(term.name for term in terms_of(COMMAND))


def term_named(name: str) -> Term:
    """The term listed under `name`.

    Raises:
        KeyError: no entry has that name, so a test that asked for it names a term that
            is gone.
    """
    for term in load_terms():
        if term.name == name:
            return term
    raise KeyError(f"tests/data/superseded-references.txt lists no term named {name}")


def assigned_variable(name: str) -> str:
    """The variable a `NAME=value` form of the term `name` assigns, as its superseded
    line holds it.

    A test that proves a variable no longer selects anything has to set it, so it reads
    the variable's name from the entry that names it.

    Raises:
        KeyError: no entry has that name.
        ValueError: the superseded line of the entry assigns no variable.
    """
    term = term_named(name)
    found = re.search(r"(?<![A-Za-z0-9_])([A-Z][A-Z0-9_]*)=", term.superseded)
    if found is None:
        raise ValueError(
            f"the superseded line of {name} assigns no variable: {term.superseded}"
        )
    return found.group(1)


def made_target(name: str) -> str:
    """The make target the superseded line of the term `name` runs, as its `make
    <target>` holds it.

    A test that proves a target is gone has to run it, so it reads the target's name
    from the entry that names it and spells nothing itself.

    Raises:
        KeyError: no entry has that name.
        ValueError: the superseded line of the entry runs no make target.
    """
    term = term_named(name)
    found = re.search(r"\bmake\s+([a-z][a-z0-9-]*)", term.superseded)
    if found is None:
        raise ValueError(
            f"the superseded line of {name} runs no make target: {term.superseded}"
        )
    return found.group(1)


def hits_in(text: str, terms: Iterable[Term] | None = None) -> list[Hit]:
    """Every line of `text` that holds a term, in line order. All terms unless `terms`
    is given."""
    chosen = load_terms() if terms is None else tuple(terms)
    found = [
        Hit(term.name, number, line)
        for term in chosen
        for number, line in term.lines_in(text)
    ]
    return sorted(found, key=lambda hit: (hit.line, hit.term))
