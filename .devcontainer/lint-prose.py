#!/usr/bin/env python3
"""Prose gate over every tracked file: no em dash and no en dash, anywhere.

The rule: the em dash (U+2014) and the en dash (U+2013) never appear. The
prose standard separates clauses with ordinary punctuation or rewrites the
sentence; the checker cannot judge a rewrite, so it refuses the character
itself, naming the file, the line number and the offending line.

The rule has no exception. It reads every line of every file it is given:
fenced code, tables, comments, strings and files that are not markdown are
all prose to it, because a dash in any of them is still a dash. `make
lint-prose` hands it every file git tracks.

There is no paragraph rule. The markdown linter's default line length
requires paragraphs and list items to wrap over several lines, and a rule
that forbade consecutive prose lines would contradict it.

Output follows .devcontainer/lint-json.py's conventions: one line per
finding on stderr, a two-space-indented summary line, exit 0 silent-success
(a one-line summary naming the file count) when everything passes, exit 1
on any finding, and exit 1 with `ERROR: no files given` when handed no file at all,
because an empty list means the caller lost its files and must not read as a pass.
There is no ignore list.
"""

from __future__ import annotations

import sys

EM_DASH = chr(0x2014)
EN_DASH = chr(0x2013)
DASH_RULES: tuple[tuple[str, str], ...] = ((EM_DASH, "em dash"), (EN_DASH, "en dash"))


def check(path: str) -> list[str]:
    """Return the finding messages for one file, empty when it passes."""
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as exc:
        return [f"{path}: could not read: {exc}"]
    except UnicodeDecodeError as exc:
        return [f"{path}: not valid UTF-8: {exc}"]

    findings: list[str] = []
    for number, line in enumerate(text.split("\n"), start=1):
        for character, name in DASH_RULES:
            if character in line:
                findings.append(
                    f"{path}: line {number}: {name} (U+{ord(character):04X}) found: "
                    f"{line.strip()}"
                )
    return findings


def main(paths: list[str]) -> int:
    if not paths:
        print("ERROR: no files given", file=sys.stderr)
        return 1
    failures = 0
    total = 0
    for path in paths:
        file_findings = check(path)
        for finding in file_findings:
            print(finding, file=sys.stderr)
        if file_findings:
            failures += 1
            total += len(file_findings)

    if failures:
        print(
            f"  {total} finding(s) in {failures} of {len(paths)} file(s) failed the "
            "prose rules",
            file=sys.stderr,
        )
        return 1
    print(f"  {len(paths)} file(s) pass the prose rules")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
