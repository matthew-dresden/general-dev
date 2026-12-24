"""What owns each tool, extension and setting of the container: the checks that stop
drift.

A container is made of sources: the core (`.devcontainer/devcontainer.json`) and one
file for each bundle (`.devcontainer/bundles/<name>.json`). Every tool, every extension
and every setting has one owner among them, and a source that holds a thing that nothing
explains is drift. These checks find it, each returning the problems it found as lines
of text (an empty list when there are none), so a test can hold the real files to them
and a test can show each one fails when it should.

- A tool is what a feature, a pipx entry or a Dockerfile step installs. What a feature
  installs is in `tests/data/feature-contents.json`, which also says which extensions a
  feature adds, so an exclusion of one can be told from an exclusion of nothing.
- A setting belongs to a namespace, and a namespace belongs to VS Code or to an
  extension. `tests/data/settings-namespaces.json` lists both, so a setting of an
  extension is kept only by a source that lists (or excludes) that extension, in itself
  or in the core.
- Two sources that disagree are drift: an extension that two of them list, a setting
  that two of them give different values, and an extension that one bundle excludes and
  another lists. The core excluding an extension a bundle lists is not a disagreement,
  it is the claim a bundle makes.
- An exclusion has to exclude something: a feature of its own source adds the extension,
  or another source lists it and the exclusion is the default that source claims back.
- A setting has to do something: the page keeps one audit of every key, with a class and
  the evidence for it, and a key the audit calls dead or ineffective is in no source.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from build_support import (
    bundle_extensions,
    bundle_features,
    bundle_pipx,
    bundle_settings,
    core_customizations,
    static_features,
)
from gd_kit.profile.bundles import BUNDLES, DOCKERFILE_STEPS

DATA = Path(__file__).resolve().parent / "data"
CORE = "core"
EXCLUSION = "-"


@dataclass(frozen=True)
class Source:
    """One place a container takes its parts from."""

    name: str
    features: Mapping[str, object]
    pipx: tuple[str, ...]
    steps: tuple[str, ...]
    extensions: tuple[str, ...]
    settings: Mapping[str, object]


@dataclass(frozen=True)
class FeatureContents:
    """What the features of the container install and add, as `feature-contents.json`
    says."""

    tools: Mapping[str, tuple[str, ...]]
    tools_from_options: Mapping[str, str]
    extensions: Mapping[str, tuple[str, ...]]


@dataclass(frozen=True)
class Namespaces:
    """Who owns the setting namespaces, as `settings-namespaces.json` says: a reason for
    each namespace VS Code owns, and the extension of each namespace an extension
    owns."""

    builtin: Mapping[str, str]
    extensions: Mapping[str, str]


def _object(document: object, where: str) -> dict[str, object]:
    assert isinstance(document, dict), f"{where} is not a JSON object"
    return {str(key): value for key, value in document.items()}


def _strings(value: object, where: str) -> tuple[str, ...]:
    assert isinstance(value, list) and all(isinstance(entry, str) for entry in value), (
        f"{where} is not a list of strings"
    )
    return tuple(str(entry) for entry in value)


def _text_map(value: object, where: str) -> dict[str, str]:
    held = _object(value, where)
    assert all(isinstance(text, str) for text in held.values()), (
        f"{where} holds a non-string"
    )
    return {key: str(text) for key, text in held.items()}


def feature_contents() -> FeatureContents:
    path = DATA / "feature-contents.json"
    document = _object(json.loads(path.read_text(encoding="utf-8")), str(path))
    tools = _object(document["tools"], f"{path} tools")
    extensions = _object(document["extensions"], f"{path} extensions")
    return FeatureContents(
        tools={
            key: _strings(value, f"{path} tools {key}") for key, value in tools.items()
        },
        tools_from_options=_text_map(
            document["tools_from_options"], f"{path} tools_from_options"
        ),
        extensions={
            key: _strings(value, f"{path} extensions {key}")
            for key, value in extensions.items()
        },
    )


def namespaces() -> Namespaces:
    path = DATA / "settings-namespaces.json"
    document = _object(json.loads(path.read_text(encoding="utf-8")), str(path))
    return Namespaces(
        builtin=_text_map(document["builtin"], f"{path} builtin"),
        extensions=_text_map(document["extensions"], f"{path} extensions"),
    )


def real_sources() -> list[Source]:
    """The core and then each bundle, from the repository's own files."""
    vscode = _object(
        core_customizations()["vscode"], "the core's `customizations.vscode`"
    )
    core = Source(
        name=CORE,
        features=static_features(),
        pipx=(),
        steps=(),
        extensions=_strings(vscode["extensions"], "the core's extensions"),
        settings=_object(vscode["settings"], "the core's settings"),
    )
    bundles = [
        Source(
            name=name,
            features=bundle_features(name),
            pipx=tuple(bundle_pipx(name)),
            steps=(DOCKERFILE_STEPS[name],) if name in DOCKERFILE_STEPS else (),
            extensions=tuple(bundle_extensions(name)),
            settings=bundle_settings(name),
        )
        for name in BUNDLES
    ]
    return [core, *bundles]


def untagged(feature_id: str) -> str:
    """`feature_id` without its tag, which follows the `:` after the last `/`."""
    head, slash, tail = feature_id.rpartition("/")
    return f"{head}{slash}{tail.partition(':')[0].partition('@')[0]}"


# ---------------------------------------------------------------------------
# tools
# ---------------------------------------------------------------------------


def tools_of(source: Source, contents: FeatureContents) -> tuple[list[str], list[str]]:
    """The tools `source` installs, in order, and the problems in finding out: a feature
    that `feature-contents.json` does not describe, and an option it reads that the
    feature lacks."""
    tools: list[str] = []
    problems: list[str] = []
    for feature_id, options in source.features.items():
        bare = untagged(feature_id)
        if bare in contents.tools:
            tools.extend(contents.tools[bare])
        elif bare in contents.tools_from_options:
            option = contents.tools_from_options[bare]
            value = options.get(option) if isinstance(options, dict) else None
            if not isinstance(value, str) or not value:
                problems.append(
                    f"{source.name}: the feature {bare} has no `{option}` option"
                )
            else:
                tools.extend(name.strip() for name in value.split(","))
        else:
            problems.append(
                f"{source.name}: the feature {bare} is in neither `tools` nor "
                "`tools_from_options` "
                "of tests/data/feature-contents.json"
            )
    tools.extend(source.pipx)
    tools.extend(source.steps)
    return tools, problems


def tool_owners(
    sources: Sequence[Source], contents: FeatureContents
) -> tuple[dict[str, str], list[str]]:
    """The owner of each tool, and the problems: a feature nothing describes, and a tool
    that two sources install."""
    owners: dict[str, str] = {}
    problems: list[str] = []
    for source in sources:
        tools, found = tools_of(source, contents)
        problems.extend(found)
        for tool in tools:
            if tool in owners:
                problems.append(
                    f"the tool {tool} is installed by {owners[tool]} and {source.name}"
                )
            else:
                owners[tool] = source.name
    return owners, problems


# ---------------------------------------------------------------------------
# settings
# ---------------------------------------------------------------------------


def namespace_of(key: str, known: Namespaces) -> str | None:
    """The longest namespace of `known` that `key` starts with, or None when it has
    none."""
    candidates = [
        namespace
        for namespace in (*known.builtin, *known.extensions)
        if key.startswith(namespace)
    ]
    return max(candidates, key=len) if candidates else None


def _bare(extension: str) -> str:
    return extension.removeprefix(EXCLUSION).casefold()


def setting_problems(sources: Sequence[Source], known: Namespaces) -> list[str]:
    """Every setting that has no owner: a key in no namespace, or a key of an extension
    that neither its source nor the core lists or excludes."""
    problems: list[str] = []
    core_extensions = {
        _bare(entry)
        for source in sources
        if source.name == CORE
        for entry in source.extensions
    }
    for source in sources:
        held = {_bare(entry) for entry in source.extensions} | core_extensions
        for key in source.settings:
            namespace = namespace_of(key, known)
            if namespace is None:
                problems.append(
                    f"{source.name}: the setting {key} is in no namespace of "
                    "tests/data/settings-namespaces.json"
                )
            elif (
                namespace in known.extensions
                and known.extensions[namespace].casefold() not in held
            ):
                problems.append(
                    f"{source.name}: the setting {key} belongs to "
                    f"{known.extensions[namespace]}, "
                    "which neither it nor the core lists or excludes"
                )
    return problems


def setting_groups(source: Source, known: Namespaces) -> list[str]:
    """The namespaces of the settings of `source`, once each, in order, written `chat.*`
    for a prefix and as they are for a language block. A key with no namespace stands
    for itself."""
    groups: list[str] = []
    for key in source.settings:
        namespace = namespace_of(key, known)
        group = key if namespace is None else namespace
        group = group if group.startswith("[") else f"{group}*"
        if group not in groups:
            groups.append(group)
    return groups


# ---------------------------------------------------------------------------
# disagreements between sources, and exclusions that exclude nothing
# ---------------------------------------------------------------------------


def conflict_problems(sources: Sequence[Source]) -> list[str]:
    problems: list[str] = []
    listed: dict[str, str] = {}
    for source in sources:
        for entry in source.extensions:
            if entry.startswith(EXCLUSION):
                continue
            key = entry.casefold()
            if key in listed:
                problems.append(
                    f"the extension {entry} is listed by {listed[key]} and "
                    f"{source.name}"
                )
            else:
                listed[key] = source.name
    for source in sources:
        if source.name == CORE:
            continue
        for entry in source.extensions:
            if entry.startswith(EXCLUSION) and _bare(entry) in listed:
                problems.append(
                    f"{source.name} excludes {entry.removeprefix(EXCLUSION)}, which "
                    f"{listed[_bare(entry)]} lists"
                )
    values: dict[str, tuple[str, str]] = {}
    for source in sources:
        for key, value in source.settings.items():
            text = json.dumps(value, sort_keys=True)
            if key in values and values[key][1] != text:
                problems.append(
                    f"the setting {key} has different values in {values[key][0]} and "
                    f"{source.name}"
                )
            values.setdefault(key, (source.name, text))
    return problems


def dead_exclusion_problems(
    sources: Sequence[Source], contents: FeatureContents
) -> list[str]:
    """Every exclusion that no feature of its source adds the extension for and that no
    other source lists, so it excludes nothing."""
    problems: list[str] = []
    for source in sources:
        added = {
            extension.casefold()
            for feature_id in source.features
            for extension in contents.extensions.get(untagged(feature_id), ())
        }
        others = {
            entry.casefold()
            for other in sources
            if other.name != source.name
            for entry in other.extensions
            if not entry.startswith(EXCLUSION)
        }
        for entry in source.extensions:
            if entry.startswith(EXCLUSION) and _bare(entry) not in added | others:
                problems.append(
                    f"{source.name}: {entry} excludes {entry.removeprefix(EXCLUSION)}, "
                    "which no "
                    "feature of it adds and no other source lists"
                )
    return problems


# ---------------------------------------------------------------------------
# the table of docs/devcontainer.md
# ---------------------------------------------------------------------------

Row = tuple[str, str, str]


def expected_rows(
    sources: Sequence[Source], contents: FeatureContents, known: Namespaces
) -> dict[Row, str]:
    """The rows `docs/devcontainer.md` holds for these sources: a row for each tool,
    each extension entry and each group of settings, as `(kind, item, owner)`, each with
    what its reason must be, or must start with, when the files fix it (the empty text
    says any reason)."""
    rows: dict[Row, str] = {}
    owners, _ = tool_owners(sources, contents)
    for tool, owner in owners.items():
        rows[("tool", tool, owner)] = ""
    for source in sources:
        for entry in source.extensions:
            rows[("extension", entry, source.name)] = ""
        for group in setting_groups(source, known):
            namespace = group.removesuffix("*")
            reason = known.extensions.get(namespace, "built-in")
            rows[("setting", group, source.name)] = reason
    return rows


def _table_under(text: str, heading: str) -> tuple[list[str], list[str]]:
    """The lines of the first Markdown table under `heading` (its header, its separator
    and its rows), and the problems: no such heading, or no table under it."""
    lines = text.splitlines()
    if heading not in lines:
        return [], [f"no heading {heading!r}"]
    start = lines.index(heading) + 1
    table: list[str] = []
    for line in lines[start:]:
        if line.startswith("#"):
            break
        if line.startswith("|"):
            table.append(line)
        elif table:
            break
    if len(table) < 3:
        return [], [f"no table under {heading!r}"]
    return table, []


def _cells(line: str) -> list[str]:
    """The cells of a table row, without the backticks around them."""
    return [cell.strip().strip("`") for cell in line.strip("|").split("|")]


def markdown_rows(
    text: str, heading: str
) -> tuple[list[tuple[str, str, str, str]], list[str]]:
    """The cells of each row of the first Markdown table under `heading`, and the
    problems.

    Backticks around a cell are dropped. The header and the separator are checked and
    not returned.
    """
    table, problems = _table_under(text, heading)
    if not table:
        return [], problems
    header = [cell.strip() for cell in table[0].strip("|").split("|")]
    if header != ["Kind", "Item", "Owner", "Reason"]:
        problems.append(f"the header is {header}, not Kind, Item, Owner, Reason")
    rows: list[tuple[str, str, str, str]] = []
    for line in table[2:]:
        cells = _cells(line)
        if len(cells) != 4:
            problems.append(f"a row of {len(cells)} cells: {line}")
            continue
        rows.append((cells[0], cells[1], cells[2], cells[3]))
    return rows, problems


def table_problems(
    rows: Sequence[tuple[str, str, str, str]], expected: Mapping[Row, str]
) -> list[str]:
    """What differs between the rows a document holds and the rows the files call
    for."""
    problems: list[str] = []
    seen: dict[Row, str] = {}
    for kind, item, owner, reason in rows:
        key = (kind, item, owner)
        if key in seen:
            problems.append(f"the row {key} is there twice")
            continue
        seen[key] = reason
        if not reason:
            problems.append(f"the row {key} gives no reason")
    for key in sorted(set(expected) - set(seen)):
        problems.append(f"the files hold {key} and the document has no row for it")
    for key in sorted(set(seen) - set(expected)):
        problems.append(f"the document has a row {key} that no file holds")
    for key, reason in seen.items():
        needed = expected.get(key, "")
        if needed and not reason.startswith(needed):
            problems.append(f"the reason of {key} is {reason!r}, not {needed!r}")
    return problems


# ---------------------------------------------------------------------------
# the audit of the settings in docs/devcontainer.md
# ---------------------------------------------------------------------------

AuditRow = tuple[str, str, str]

# The classes of the audit and, for each, the evidence a row of that class may give. A
# KEEP key is registered with a scope that the machine settings honor, and the evidence
# is that scope. A DEAD key is registered by nothing, deprecated by its own message, or
# held with a value of another type than the one registered, which VS Code reads as
# absent. An INEFFECTIVE key is registered with the application scope, which the machine
# settings drop. An UNSURE key stays, and the page says what could not be settled.
AUDIT_EVIDENCE: Mapping[str, tuple[str, ...]] = {
    "KEEP": ("window", "resource", "language", "overridable"),
    "DEAD": ("unregistered", "deprecated", "inert"),
    "INEFFECTIVE": ("app",),
    "UNSURE": ("see below",),
}
AUDIT_REMOVED = ("DEAD", "INEFFECTIVE")
AUDIT_HEADER = ["Key", "Class", "Evidence"]


def audit_rows(text: str, heading: str) -> tuple[list[AuditRow], list[str]]:
    """The rows of the first Markdown table under `heading` as `(key, class, evidence)`,
    and the problems in reading it. Backticks around a cell are dropped."""
    table, problems = _table_under(text, heading)
    if not table:
        return [], problems
    header = [cell.strip() for cell in table[0].strip("|").split("|")]
    if header != AUDIT_HEADER:
        problems.append(f"the header is {header}, not {', '.join(AUDIT_HEADER)}")
    rows: list[AuditRow] = []
    for line in table[2:]:
        cells = _cells(line)
        if len(cells) != len(AUDIT_HEADER):
            problems.append(f"a row of {len(cells)} cells: {line}")
            continue
        rows.append((cells[0], cells[1], cells[2]))
    return rows, problems


def _text_after_the_table(text: str, heading: str) -> str:
    """The text of the section under `heading` that follows its last table row, up to
    the next heading of its level; empty when there is no such section."""
    lines = text.splitlines()
    if heading not in lines:
        return ""
    start = lines.index(heading) + 1
    end = next(
        (index for index in range(start, len(lines)) if lines[index].startswith("## ")),
        None,
    )
    section = lines[start : len(lines) if end is None else end]
    last = max(
        (index for index, line in enumerate(section) if line.startswith("|")),
        default=-1,
    )
    return "\n".join(section[last + 1 :])


def unsure_problems(text: str, heading: str) -> list[str]:
    """The `UNSURE` keys of the audit that the notes under its table do not name in
    backticks, and the problems in reading the table. The class says the sources could
    not settle the key and that the notes say what is open, so a key the notes never
    name is an open question nobody asked."""
    rows, problems = audit_rows(text, heading)
    notes = _text_after_the_table(text, heading)
    problems.extend(
        f"the UNSURE key {key} is not named in backticks in the notes under the table"
        for key, kind, _ in rows
        if kind == "UNSURE" and f"`{key}`" not in notes
    )
    return problems


def setting_keys(sources: Sequence[Source]) -> set[str]:
    """Every setting key that any source holds."""
    return {key for source in sources for key in source.settings}


def audit_problems(rows: Sequence[AuditRow], held: Collection[str]) -> list[str]:
    """What differs between the audit and the settings the files hold: a key with two
    rows, a class or an evidence the audit does not know, a key that is removed and that
    a file holds, a key that is kept and that no file holds, and a key that a file holds
    with no row."""
    problems: list[str] = []
    seen: set[str] = set()
    for key, kind, evidence in rows:
        if key in seen:
            problems.append(f"the key {key} has two rows")
            continue
        seen.add(key)
        if kind not in AUDIT_EVIDENCE:
            problems.append(
                f"the class of {key} is {kind!r}, not one of {sorted(AUDIT_EVIDENCE)}"
            )
            continue
        if evidence not in AUDIT_EVIDENCE[kind]:
            problems.append(
                f"the evidence of the {kind} key {key} is {evidence!r}, not one of "
                f"{list(AUDIT_EVIDENCE[kind])}"
            )
        if kind in AUDIT_REMOVED and key in held:
            problems.append(f"the key {key} is {kind} and a file still holds it")
        if kind not in AUDIT_REMOVED and key not in held:
            problems.append(f"the key {key} is {kind} and no file holds it")
    problems.extend(
        f"a file holds the key {key} and the audit has no row for it"
        for key in sorted(set(held) - seen)
    )
    return problems
