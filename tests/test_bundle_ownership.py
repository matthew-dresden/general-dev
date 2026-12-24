"""Every tool, extension and setting of the container has an owner, and nothing drifts
from it.

The container is the core and the bundles a profile lists, each a file of its own. What
it holds can drift from why it holds it: a tool is added to a bundle and no probe checks
it, a setting outlives the extension it configured, an exclusion keeps excluding
something no feature adds any more, a bundle takes over a setting the core already gives
another value. The rules that stop that are in `tests/ownership_support.py`, and
`docs/devcontainer.md` keeps one table that says, for each tool, extension and group of
settings, who owns it and why.

The first half holds the repository's own files to the rules. The second half runs each
rule on sources made for the case, so that each can be seen to fail: a rule that no case
can fail holds nothing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path

import pytest
from gd_kit.profile.bundles import BUNDLE_COMMANDS, BUNDLES
from ownership_support import (
    AUDIT_EVIDENCE,
    AUDIT_REMOVED,
    CORE,
    FeatureContents,
    Namespaces,
    Source,
    audit_problems,
    audit_rows,
    conflict_problems,
    dead_exclusion_problems,
    expected_rows,
    feature_contents,
    markdown_rows,
    namespace_of,
    namespaces,
    real_sources,
    setting_groups,
    setting_keys,
    setting_problems,
    table_problems,
    tool_owners,
    tools_of,
    unsure_problems,
    untagged,
)

_ROOT = Path(__file__).resolve().parents[1]
_PAGE = _ROOT / "docs" / "devcontainer.md"
_HEADING = "## What owns each tool, extension and setting"
_AUDIT_HEADING = "## Audit of the settings"


# ---------------------------------------------------------------------------
# the repository's own files
# ---------------------------------------------------------------------------


def test_every_feature_is_described_and_every_tool_has_one_owner() -> None:
    _, problems = tool_owners(real_sources(), feature_contents())

    assert problems == []


@pytest.mark.parametrize("name", BUNDLES)
def test_the_tools_of_a_bundle_are_the_commands_the_probe_of_the_container_runs(
    name: str,
) -> None:
    (source,) = [source for source in real_sources() if source.name == name]

    tools, problems = tools_of(source, feature_contents())

    assert problems == []
    assert sorted(tools) == sorted(BUNDLE_COMMANDS[name]), (
        f"the {name} bundle installs {tools} and its probe looks for "
        f"{BUNDLE_COMMANDS[name]}"
    )


def test_every_setting_has_an_owner() -> None:
    assert setting_problems(real_sources(), namespaces()) == []


def test_no_two_sources_disagree_about_an_extension_or_a_setting() -> None:
    assert conflict_problems(real_sources()) == []


def test_no_exclusion_excludes_nothing() -> None:
    assert dead_exclusion_problems(real_sources(), feature_contents()) == []


def test_the_data_files_describe_only_what_a_source_holds() -> None:
    """A feature or a namespace that no source uses is a line that rots: it is there to
    be wrong."""
    sources = real_sources()
    contents = feature_contents()
    known = namespaces()
    used_features = {
        untagged(feature) for source in sources for feature in source.features
    }
    used_namespaces = {
        namespace_of(key, known) for source in sources for key in source.settings
    } - {None}

    described = {*contents.tools, *contents.tools_from_options}
    assert sorted(described - used_features) == [], (
        "described features no source installs"
    )
    assert sorted(set(contents.extensions) - used_features) == []
    assert sorted({*known.builtin, *known.extensions} - used_namespaces) == [], (
        "namespaces with no setting"
    )


def test_a_namespace_belongs_to_vscode_or_to_an_extension_and_not_to_both() -> None:
    known = namespaces()

    assert sorted(set(known.builtin) & set(known.extensions)) == []


def test_every_bundle_and_the_core_has_a_source() -> None:
    assert [source.name for source in real_sources()] == [CORE, *BUNDLES]


def test_page_has_a_row_for_every_tool_extension_and_settings_group_it_holds() -> None:
    rows, problems = markdown_rows(_PAGE.read_text(encoding="utf-8"), _HEADING)
    expected = expected_rows(real_sources(), feature_contents(), namespaces())

    assert problems == []
    assert table_problems(rows, expected) == []


def _audit_section() -> str:
    """The text of the audit, from its heading to the next heading of its level."""
    text = _PAGE.read_text(encoding="utf-8")
    assert _AUDIT_HEADING in text.splitlines(), f"{_PAGE} has no {_AUDIT_HEADING!r}"
    start = text.index(f"{_AUDIT_HEADING}\n")
    end = text.find("\n## ", start + 1)
    return text[start:] if end == -1 else text[start:end]


def test_the_audit_has_a_row_for_every_setting_and_the_files_hold_what_it_keeps() -> (
    None
):
    rows, problems = audit_rows(_PAGE.read_text(encoding="utf-8"), _AUDIT_HEADING)

    assert problems == []
    assert audit_problems(rows, setting_keys(real_sources())) == []


def test_every_unsure_key_of_the_audit_is_named_in_the_notes_under_its_table() -> None:
    assert unsure_problems(_PAGE.read_text(encoding="utf-8"), _AUDIT_HEADING) == []


def test_the_audit_says_what_each_class_and_each_evidence_it_gives_means() -> None:
    section = _audit_section()

    for kind, evidences in AUDIT_EVIDENCE.items():
        assert f"- `{kind}`" in section, f"the audit does not say what {kind} means"
        for evidence in evidences:
            assert f"- `{evidence}`" in section, (
                f"the audit does not say what {evidence} means"
            )


_TELEMETRY_HEADING = "### Telemetry"


def test_page_says_once_where_vscode_telemetry_is_set_and_audit_links_to_it() -> None:
    """Telemetry is an application scope setting of the user, which the machine settings
    of the container cannot set. The one subsection says so and where to set it, and the
    lead of the audit, which also says that the machine settings drop that scope, links
    to it."""
    said = [
        path.name
        for path in sorted((_ROOT / "docs").rglob("*.md"))
        for _ in range(path.read_text(encoding="utf-8").count("organization policy"))
    ]
    section = _audit_section()
    home = section.split(f"\n{_TELEMETRY_HEADING}\n", 1)

    assert len(home) == 2, f"the audit has no {_TELEMETRY_HEADING!r} subsection"
    subsection = home[1].split("\n#", 1)[0]
    for needed in ("application scope", "user settings", "organization policy"):
        assert needed in subsection, f"the telemetry subsection does not say {needed!r}"
    assert said == [_PAGE.name], (
        f"where telemetry is set is said once, and it is said in {said}"
    )
    assert section.index("(#telemetry)") < section.index(
        "| Key | Class | Evidence |"
    ), "the lead of the audit links to the one place that says where telemetry is set"


def test_the_audit_says_how_it_was_made_and_which_scope_the_machine_settings_drop() -> (
    None
):
    section = _audit_section()

    for needed in ("VS Code 1.", "machine settings", "application scope"):
        assert needed in section, f"the audit does not mention {needed!r}"


# ---------------------------------------------------------------------------
# the rules, on sources made for the case
# ---------------------------------------------------------------------------

_FEATURE = "ghcr.io/example/features"
_CONTENTS = FeatureContents(
    tools={f"{_FEATURE}/one": ("one",), f"{_FEATURE}/two": ("two-a", "two-b")},
    tools_from_options={f"{_FEATURE}/pkg": "package"},
    extensions={f"{_FEATURE}/one": ("pub.added",)},
)
_NAMESPACES = Namespaces(
    builtin={"editor.": "the editor", "github.copilot.": "Copilot"},
    extensions={"lint.": "pub.lint", "[python]": "pub.fmt", "github.": "pub.github"},
)


def a_source(
    name: str,
    *,
    features: Mapping[str, object] | None = None,
    pipx: Sequence[str] = (),
    steps: Sequence[str] = (),
    extensions: Sequence[str] = (),
    settings: Mapping[str, object] | None = None,
) -> Source:
    return Source(
        name=name,
        features=features or {},
        pipx=tuple(pipx),
        steps=tuple(steps),
        extensions=tuple(extensions),
        settings=settings or {},
    )


def test_tools_of_a_source_are_its_features_then_its_pipx_then_its_steps() -> None:
    source = a_source(
        "a",
        features={
            f"{_FEATURE}/two:1": {},
            f"{_FEATURE}/pkg:2": {"package": "left, right"},
            f"{_FEATURE}/one@sha256:abc": {},
        },
        pipx=["pipx-tool"],
        steps=["step-tool"],
    )

    tools, problems = tools_of(source, _CONTENTS)

    assert problems == []
    assert tools == ["two-a", "two-b", "left", "right", "one", "pipx-tool", "step-tool"]


@pytest.mark.parametrize("options", [{}, {"package": ""}, {"package": 1}, "text"])
def test_a_feature_whose_tools_come_from_an_option_it_lacks_is_a_problem(
    options: object,
) -> None:
    source = a_source("a", features={f"{_FEATURE}/pkg:1": options})

    tools, problems = tools_of(source, _CONTENTS)

    assert tools == []
    assert len(problems) == 1 and "package" in problems[0]


def test_a_feature_nothing_describes_is_a_problem_naming_it() -> None:
    source = a_source("a", features={f"{_FEATURE}/unknown:1": {}})

    _, problems = tools_of(source, _CONTENTS)

    assert len(problems) == 1
    assert (
        f"{_FEATURE}/unknown" in problems[0] and "feature-contents.json" in problems[0]
    )


def test_a_tool_two_sources_install_is_a_problem_naming_both() -> None:
    sources = [
        a_source("a", features={f"{_FEATURE}/one:1": {}}),
        a_source("b", pipx=["one"]),
    ]

    owners, problems = tool_owners(sources, _CONTENTS)

    assert owners == {"one": "a"}
    assert len(problems) == 1 and "one" in problems[0] and "a and b" in problems[0]


def test_each_tool_has_the_source_that_installs_it_for_an_owner() -> None:
    sources = [a_source("a", pipx=["x"]), a_source("b", steps=["y"], pipx=["z"])]

    owners, problems = tool_owners(sources, _CONTENTS)

    assert problems == []
    assert owners == {"x": "a", "y": "b", "z": "b"}


@pytest.mark.parametrize(
    ("key", "namespace"),
    [
        ("editor.tabSize", "editor."),
        ("github.copilot.enable", "github.copilot."),
        ("github.other", "github."),
        ("[python]", "[python]"),
        ("lint.rule", "lint."),
        ("unknown.key", None),
        ("edit", None),
    ],
)
def test_a_key_belongs_to_the_longest_namespace_it_starts_with(
    key: str, namespace: str | None
) -> None:
    assert namespace_of(key, _NAMESPACES) == namespace


def test_the_longer_namespace_of_an_extension_wins_over_a_shorter_one_of_vscode() -> (
    None
):
    """Whichever of the two the longer one belongs to, so the order the namespaces are
    held in does not decide who owns a key."""
    known = Namespaces(
        builtin={"github.copilot.": "Copilot"},
        extensions={"github.copilot.chat.": "pub.chat"},
    )
    flipped = Namespaces(
        builtin={"github.copilot.chat.": "Copilot Chat"},
        extensions={"github.copilot.": "pub.copilot"},
    )

    assert namespace_of("github.copilot.chat.model", known) == "github.copilot.chat."
    assert namespace_of("github.copilot.enable", known) == "github.copilot."
    assert namespace_of("github.copilot.chat.model", flipped) == "github.copilot.chat."
    owned = setting_problems(
        [a_source("a", settings={"github.copilot.chat.model": 1})], known
    )
    assert len(owned) == 1 and "pub.chat" in owned[0], (
        "the setting is the extension's to own"
    )


def test_a_setting_of_vscode_needs_nothing_listed() -> None:
    sources = [a_source(CORE, settings={"editor.tabSize": 2})]

    assert setting_problems(sources, _NAMESPACES) == []


def test_a_setting_in_no_namespace_has_no_owner() -> None:
    sources = [a_source("a", settings={"unknown.key": 1})]

    problems = setting_problems(sources, _NAMESPACES)

    assert len(problems) == 1 and "unknown.key" in problems[0] and "a:" in problems[0]


def test_a_setting_of_an_extension_the_source_lists_or_excludes_has_an_owner() -> None:
    for entry in ("pub.lint", "-pub.lint", "PUB.Lint"):
        sources = [a_source("a", extensions=[entry], settings={"lint.rule": 1})]

        assert setting_problems(sources, _NAMESPACES) == [], entry


def test_a_setting_of_an_extension_the_core_lists_has_an_owner_in_a_bundle() -> None:
    sources = [
        a_source(CORE, extensions=["pub.lint"]),
        a_source("bundle", settings={"lint.rule": 1}),
    ]

    assert setting_problems(sources, _NAMESPACES) == []


def test_a_setting_of_an_extension_that_only_another_bundle_lists_has_no_owner() -> (
    None
):
    sources = [
        a_source(CORE),
        a_source("one", extensions=["pub.lint"]),
        a_source("two", settings={"lint.rule": 1}),
    ]

    problems = setting_problems(sources, _NAMESPACES)

    assert len(problems) == 1 and "two:" in problems[0] and "pub.lint" in problems[0]


def test_a_setting_of_an_extension_with_no_source_listing_it_names_the_extension() -> (
    None
):
    sources = [a_source(CORE, settings={"[python]": {"x": 1}})]

    problems = setting_problems(sources, _NAMESPACES)

    assert len(problems) == 1 and "pub.fmt" in problems[0]


def test_the_groups_of_settings_are_the_namespaces_once_each_in_order() -> None:
    source = a_source(
        "a",
        settings={
            "editor.one": 1,
            "lint.a": 1,
            "editor.two": 2,
            "[python]": {},
            "github.copilot.enable": True,
            "strange": 0,
        },
    )

    assert setting_groups(source, _NAMESPACES) == [
        "editor.*",
        "lint.*",
        "[python]",
        "github.copilot.*",
        "strange*",
    ]


def test_an_extension_two_sources_list_is_a_conflict_whatever_the_case() -> None:
    sources = [
        a_source(CORE, extensions=["Pub.Ext"]),
        a_source("b", extensions=["pub.ext"]),
    ]

    problems = conflict_problems(sources)

    assert len(problems) == 1 and "core and b" in problems[0]


def test_a_bundle_that_excludes_what_another_source_lists_is_a_conflict() -> None:
    sources = [
        a_source(CORE, extensions=["pub.ext"]),
        a_source("b", extensions=["-pub.ext"]),
    ]

    problems = conflict_problems(sources)

    assert (
        len(problems) == 1
        and "b excludes pub.ext" in problems[0]
        and "core lists" in problems[0]
    )


def test_core_that_excludes_what_a_bundle_lists_is_the_claim_not_a_conflict() -> None:
    sources = [
        a_source(CORE, extensions=["-pub.ext"]),
        a_source("b", extensions=["pub.ext"]),
    ]

    assert conflict_problems(sources) == []


def test_two_sources_that_both_exclude_an_extension_do_not_conflict() -> None:
    sources = [
        a_source(CORE, extensions=["-pub.ext"]),
        a_source("b", extensions=["-pub.ext"]),
    ]

    assert conflict_problems(sources) == []


def test_a_setting_two_sources_give_different_values_is_a_conflict_naming_both() -> (
    None
):
    sources = [
        a_source(CORE, settings={"editor.x": {"a": 1, "b": [1]}}),
        a_source("b", settings={"editor.x": {"a": 1, "b": [2]}}),
    ]

    problems = conflict_problems(sources)

    assert (
        len(problems) == 1 and "editor.x" in problems[0] and "core and b" in problems[0]
    )


@pytest.mark.parametrize(
    ("left", "right"), [(True, 1), (1, 1.0), ("1", 1), (None, False)]
)
def test_values_that_python_calls_equal_and_json_does_not_are_a_conflict(
    left: object, right: object
) -> None:
    sources = [
        a_source(CORE, settings={"k": left}),
        a_source("b", settings={"k": right}),
    ]

    assert len(conflict_problems(sources)) == 1


def test_a_setting_two_sources_give_the_same_value_is_not_a_conflict() -> None:
    sources = [
        a_source(CORE, settings={"editor.x": {"a": 1, "b": 2}}),
        a_source("b", settings={"editor.x": {"b": 2, "a": 1}}),
    ]

    assert conflict_problems(sources) == []


def test_an_exclusion_of_an_extension_a_feature_of_its_source_adds_is_live() -> None:
    sources = [
        a_source(CORE, features={f"{_FEATURE}/one:1": {}}, extensions=["-PUB.added"])
    ]

    assert dead_exclusion_problems(sources, _CONTENTS) == []


def test_an_exclusion_of_an_extension_another_source_lists_is_live() -> None:
    sources = [
        a_source(CORE, extensions=["-pub.ext"]),
        a_source("b", extensions=["pub.ext"]),
    ]

    assert dead_exclusion_problems(sources, _CONTENTS) == []


def test_an_exclusion_that_excludes_nothing_is_a_problem_naming_it_and_its_source() -> (
    None
):
    sources = [
        a_source(CORE, features={f"{_FEATURE}/one:1": {}}, extensions=["-pub.other"]),
        a_source("b", features={f"{_FEATURE}/two:1": {}}, extensions=["-pub.added"]),
    ]

    problems = dead_exclusion_problems(sources, _CONTENTS)

    assert len(problems) == 2
    assert "core:" in problems[0] and "pub.other" in problems[0]
    assert "b:" in problems[1] and "pub.added" in problems[1], (
        "a feature of another source adds it, which is not this source's to exclude"
    )


def test_an_exclusion_does_not_exclude_what_its_own_source_lists() -> None:
    sources = [a_source("a", extensions=["pub.ext", "-pub.ext"])]

    assert len(dead_exclusion_problems(sources, _CONTENTS)) == 1


# ---------------------------------------------------------------------------
# the table
# ---------------------------------------------------------------------------


def a_page(*lines: str, heading: str = _HEADING) -> str:
    return "\n".join(
        ["# Page", "", heading, "", *lines, "", "## After", "", "| x | y |"]
    )


_HEADER = ("| Kind | Item | Owner | Reason |", "| --- | --- | --- | --- |")


def test_the_rows_of_the_table_are_read_without_their_backticks() -> None:
    page = a_page(
        *_HEADER,
        "| tool | `ruff` | python | linter |",
        "| setting | `chat.*` | core | built-in |",
    )

    rows, problems = markdown_rows(page, _HEADING)

    assert problems == []
    assert rows == [
        ("tool", "ruff", "python", "linter"),
        ("setting", "chat.*", "core", "built-in"),
    ]


def test_a_table_ends_at_the_first_line_that_is_not_a_row() -> None:
    page = a_page(
        *_HEADER, "| tool | a | core | r |", "text", "| tool | b | core | r |"
    )

    rows, _ = markdown_rows(page, _HEADING)

    assert [row[1] for row in rows] == ["a"]


@pytest.mark.parametrize(
    ("page", "fragment"),
    [
        ("# Page\n\n## Other\n", "no heading"),
        (a_page("no table here"), "no table"),
        (a_page(*_HEADER), "no table"),
        (
            a_page(
                "| Kind | Item | Owner |",
                "| --- | --- | --- |",
                "| tool | a | core |",
            ),
            "header",
        ),
        (a_page(*_HEADER, "| tool | a | core |"), "3 cells"),
    ],
    ids=["no heading", "no table", "no rows", "another header", "a short row"],
)
def test_a_page_with_no_table_or_a_wrong_one_is_a_problem(
    page: str, fragment: str
) -> None:
    _, problems = markdown_rows(page, _HEADING)

    assert any(fragment in problem for problem in problems), problems


_ROWS = [
    ("tool", "x", "a", "why"),
    ("extension", "pub.ext", "core", "why"),
    ("setting", "lint.*", "core", "pub.lint"),
]
_EXPECTED: dict[tuple[str, str, str], str] = {
    ("tool", "x", "a"): "",
    ("extension", "pub.ext", "core"): "",
    ("setting", "lint.*", "core"): "pub.lint",
}


def test_a_table_that_holds_what_the_files_hold_has_no_problem() -> None:
    assert table_problems(_ROWS, _EXPECTED) == []


def test_a_row_the_files_call_for_and_the_table_lacks_is_a_problem() -> None:
    problems = table_problems(_ROWS[:2], _EXPECTED)

    assert len(problems) == 1 and "lint.*" in problems[0] and "no row" in problems[0]


def test_a_row_no_file_calls_for_is_a_problem() -> None:
    problems = table_problems([*_ROWS, ("tool", "extra", "a", "why")], _EXPECTED)

    assert len(problems) == 1 and "extra" in problems[0] and "no file" in problems[0]


def test_a_row_with_the_wrong_owner_is_two_problems() -> None:
    rows = [("tool", "x", "other", "why"), *_ROWS[1:]]

    assert len(table_problems(rows, _EXPECTED)) == 2


def test_a_row_twice_is_a_problem() -> None:
    problems = table_problems([*_ROWS, _ROWS[0]], _EXPECTED)

    assert len(problems) == 1 and "twice" in problems[0]


def test_a_row_with_no_reason_is_a_problem() -> None:
    rows = [("tool", "x", "a", ""), *_ROWS[1:]]

    problems = table_problems(rows, _EXPECTED)

    assert len(problems) == 1 and "no reason" in problems[0]


def test_a_row_whose_reason_is_not_the_one_the_files_fix_is_a_problem() -> None:
    rows = [*_ROWS[:2], ("setting", "lint.*", "core", "something else")]

    problems = table_problems(rows, _EXPECTED)

    assert len(problems) == 1 and "pub.lint" in problems[0]


def test_the_rows_the_files_call_for_are_a_tool_an_extension_and_a_group_each() -> None:
    sources = [
        a_source(
            CORE,
            features={f"{_FEATURE}/two:1": {}},
            extensions=["-pub.added", "pub.lint"],
            settings={"editor.a": 1, "lint.b": 2, "lint.c": 3},
        ),
        a_source("b", pipx=["tool"], steps=["step"], settings={"[python]": {}}),
    ]

    rows = expected_rows(sources, _CONTENTS, _NAMESPACES)

    assert rows == {
        ("tool", "two-a", CORE): "",
        ("tool", "two-b", CORE): "",
        ("tool", "tool", "b"): "",
        ("tool", "step", "b"): "",
        ("extension", "-pub.added", CORE): "",
        ("extension", "pub.lint", CORE): "",
        ("setting", "editor.*", CORE): "built-in",
        ("setting", "lint.*", CORE): "pub.lint",
        ("setting", "[python]", "b"): "pub.fmt",
    }


# ---------------------------------------------------------------------------
# the audit
# ---------------------------------------------------------------------------

_AUDIT_HEADER = ("| Key | Class | Evidence |", "| --- | --- | --- |")


def test_the_rows_of_the_audit_are_read_without_their_backticks() -> None:
    page = a_page(
        *_AUDIT_HEADER,
        "| `editor.a` | KEEP | window |",
        "| `[python]` | KEEP | language |",
        heading=_AUDIT_HEADING,
    )

    rows, problems = audit_rows(page, _AUDIT_HEADING)

    assert problems == []
    assert rows == [("editor.a", "KEEP", "window"), ("[python]", "KEEP", "language")]


@pytest.mark.parametrize(
    ("page", "fragment"),
    [
        ("# Page\n\n## Other\n", "no heading"),
        (a_page("no table", heading=_AUDIT_HEADING), "no table"),
        (
            a_page(
                "| Key | Class |",
                "| --- | --- |",
                "| a | KEEP |",
                heading=_AUDIT_HEADING,
            ),
            "header",
        ),
        (a_page(*_AUDIT_HEADER, "| a | KEEP |", heading=_AUDIT_HEADING), "2 cells"),
    ],
    ids=["no heading", "no table", "another header", "a short row"],
)
def test_an_audit_with_no_table_or_a_wrong_one_is_a_problem(
    page: str, fragment: str
) -> None:
    _, problems = audit_rows(page, _AUDIT_HEADING)

    assert any(fragment in problem for problem in problems), problems


_UNSURE_ROW = "| `telemetry.x` | UNSURE | see below |"


@pytest.mark.parametrize(
    ("notes", "named"),
    [
        (["- `telemetry.x` stays because nothing settles it."], True),
        (["Open questions: `telemetry.x`, and nothing else."], True),
        (["- telemetry.x stays because nothing settles it."], False),
        (["- `telemetry.xyz` is another key."], False),
        ([], False),
    ],
    ids=["a bullet", "a sentence", "no backticks", "another key", "no notes"],
)
def test_an_unsure_key_the_notes_under_the_table_do_not_name_in_backticks_is_a_problem(
    notes: list[str], named: bool
) -> None:
    page = a_page(*_AUDIT_HEADER, _UNSURE_ROW, "", *notes, heading=_AUDIT_HEADING)

    problems = unsure_problems(page, _AUDIT_HEADING)

    assert (problems == []) is named, problems
    assert named or any("telemetry.x" in problem for problem in problems)


def test_an_unsure_key_named_only_in_the_table_or_before_it_is_not_explained() -> None:
    before = ["The key `telemetry.x` is open.", ""]
    page = a_page(*before, *_AUDIT_HEADER, _UNSURE_ROW, heading=_AUDIT_HEADING)

    assert len(unsure_problems(page, _AUDIT_HEADING)) == 1


def test_a_key_the_audit_keeps_needs_no_note() -> None:
    page = a_page(
        *_AUDIT_HEADER, "| `editor.a` | KEEP | window |", heading=_AUDIT_HEADING
    )

    assert unsure_problems(page, _AUDIT_HEADING) == []


def test_a_note_in_another_section_does_not_explain_an_unsure_key() -> None:
    page = (
        a_page(*_AUDIT_HEADER, _UNSURE_ROW, heading=_AUDIT_HEADING)
        + "\n\n`telemetry.x`\n"
    )

    assert len(unsure_problems(page, _AUDIT_HEADING)) == 1


_AUDITED = [
    ("editor.a", "KEEP", "window"),
    ("chat.old", "DEAD", "unregistered"),
    ("chat.deprecated", "DEAD", "deprecated"),
    ("chat.mistyped", "DEAD", "inert"),
    ("chat.gone", "INEFFECTIVE", "app"),
    ("telemetry.x", "UNSURE", "see below"),
]
_HELD = {"editor.a", "telemetry.x"}


def test_an_audit_that_matches_the_files_has_no_problem() -> None:
    assert audit_problems(_AUDITED, _HELD) == []


def test_the_settings_of_every_source_are_the_settings_the_files_hold() -> None:
    sources = [
        a_source(CORE, settings={"editor.a": 1, "editor.b": 2}),
        a_source("b", settings={"editor.b": 2, "[python]": {}}),
    ]

    assert setting_keys(sources) == {"editor.a", "editor.b", "[python]"}


def test_a_key_held_by_a_file_with_no_row_is_a_problem_naming_it() -> None:
    problems = audit_problems(_AUDITED, {*_HELD, "editor.new"})

    assert (
        len(problems) == 1 and "editor.new" in problems[0] and "no row" in problems[0]
    )


@pytest.mark.parametrize(
    "kind", [kind for kind in AUDIT_EVIDENCE if kind not in AUDIT_REMOVED]
)
def test_a_key_the_audit_keeps_and_no_file_holds_is_a_problem(kind: str) -> None:
    evidence = AUDIT_EVIDENCE[kind][0]

    problems = audit_problems([("editor.a", kind, evidence)], set())

    assert (
        len(problems) == 1
        and "editor.a" in problems[0]
        and "no file holds" in problems[0]
    )


@pytest.mark.parametrize("kind", AUDIT_REMOVED)
def test_a_key_the_audit_removes_and_a_file_holds_is_a_problem(kind: str) -> None:
    evidence = AUDIT_EVIDENCE[kind][0]

    problems = audit_problems([("editor.a", kind, evidence)], {"editor.a"})

    assert (
        len(problems) == 1
        and "editor.a" in problems[0]
        and "still holds" in problems[0]
    )


def test_a_key_with_two_rows_is_a_problem() -> None:
    problems = audit_problems([*_AUDITED, _AUDITED[0]], _HELD)

    assert (
        len(problems) == 1 and "editor.a" in problems[0] and "two rows" in problems[0]
    )


def test_a_class_the_audit_does_not_know_is_a_problem() -> None:
    problems = audit_problems([("editor.a", "MOVE", "window")], {"editor.a"})

    assert len(problems) == 1 and "MOVE" in problems[0] and "editor.a" in problems[0]


@pytest.mark.parametrize(
    ("kind", "evidence"),
    [
        ("KEEP", "unregistered"),
        ("KEEP", "app"),
        ("DEAD", "window"),
        ("DEAD", "app"),
        ("INEFFECTIVE", "deprecated"),
        ("INEFFECTIVE", "window"),
        ("UNSURE", "window"),
        ("KEEP", "inert"),
        ("INEFFECTIVE", "inert"),
        ("UNSURE", "inert"),
        ("KEEP", ""),
    ],
)
def test_an_evidence_that_does_not_belong_to_the_class_is_a_problem(
    kind: str, evidence: str
) -> None:
    held = set() if kind in AUDIT_REMOVED else {"editor.a"}

    problems = audit_problems([("editor.a", kind, evidence)], held)

    assert len(problems) == 1 and "evidence" in problems[0] and kind in problems[0]


def test_each_audit_class_gives_evidence_and_no_evidence_serves_two_classes() -> None:
    every = [
        evidence for evidences in AUDIT_EVIDENCE.values() for evidence in evidences
    ]

    assert all(AUDIT_EVIDENCE.values())
    assert len(every) == len(set(every))
