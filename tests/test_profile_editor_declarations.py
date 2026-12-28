"""The profile's editor declarations: the `extensions` list and the
`postAttachCommand` key, and what a build makes of them.

Both keys are optional and additive, so `schema` stays `1` and a profile that holds
neither is the profile it always was (the rule `setup` set, which this follows). The
schema checks the shape of both and nothing else: an extension id is
`publisher.name`, each part letters and digits with single hyphens between them and
one dot between the parts, and the list holds each id once, however its case is
written, since the editor reads an id without regard to case; the command is one
line of printable text with no space at either end.

The build composes, and never clobbers: the override's extensions are the core's,
then each selected bundle's, then the profile's, each once, so an id the profile
lists that a source already lists is not repeated and one it lists after an
exclusion is installed, the profile being the last word; and the override's
`postAttachCommand` is the base configuration's own value, then the profile's
command, so the hooks the definition runs keep running first. The build stamps what
the profile declared on the container as labels, so `docker inspect` answers what
the profile declared without a build log, and a field removed from the profile is
not stamped again.

The schema cases run `load_profile` against the fixture profile changed one key at a
time. The build cases run the `profile-override` command in a child process, the way
`tests/test_override_config.py` does, whose helpers these cases reuse. The document
cases read the two pages.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from build_support import REPO_CONFIG_DIR, base_configuration, bundle_extensions
from devcontainer_config import containers
from devcontainer_config.hostprobe import read_positive_seconds
from markdown_blocks import collapse
from profile_select_support import child_environment
from profile_support import changed, fixture_document, load, problems_of, write_profile
from test_override_config import (
    PROFILE,
    core_extensions,
    labels_of,
    mapping,
    run_override,
    sequence,
    settings_for,
)

_PAGE = Path("docs") / "profiles.md"
_CONTAINER_PAGE = Path("docs") / "devcontainer.md"
_TIMEOUT_ENV_VAR = "OVERRIDE_CONFIG_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

# An id the core excludes by default and one it installs, and one nothing committed
# names, which is what a profile adds that is its own.
_AUTOPEP8 = "ms-python.autopep8"
_GITLENS = "eamodio.gitlens"
# The id the terraform bundle, one of the default bundles, lists; spelled once here
# with the case the bundle file gives it, which the bundle's own tests pin.
_TERRAFORM = "HashiCorp.terraform"

# The extension ids the default bundles hold, read from the files the build reads,
# so this file writes no second copy of them.
_DEFAULT_BUNDLE_EXTENSION_FILES = ("aws", "azure", "k8s", "terraform")

# The keys this unit adds, the one place the case spells them.
_EXTENSIONS_KEY = "extensions"
_COMMAND_KEY = "postAttachCommand"

# What a case hands when the key must be in the document and hold nothing, which is
# one of the shapes the command is refused in. `None` on its own leaves the key out,
# because that is what a profile without the key is.
_GIVEN_NONE = object()

# The command the test profile declares, and one that is none of the things a
# command may be.
_A_COMMAND = "profile-doctor --quick"
_A_MALFORMED_ID = "no dot in this one"


def _root() -> Path:
    from devcontainer_config.repo import find_root

    return find_root(Path(__file__).resolve().parent)


def _text(relative: Path) -> str:
    return (_root() / relative).read_text(encoding="utf-8")


def _document(
    *,
    extensions: object = None,
    command: object = None,
    bundles: list[str] | None = None,
) -> dict[str, object]:
    """The fixture profile with the editor keys this case is about."""
    edits: list[tuple[tuple[str, ...], object]] = []
    if bundles is not None:
        edits.append((("bundles",), bundles))
    if extensions is not None:
        edits.append(((_EXTENSIONS_KEY,), extensions))
    if command is not None:
        edits.append(((_COMMAND_KEY,), None if command is _GIVEN_NONE else command))
    return changed(fixture_document(), *edits)


def _editor_profile(
    tmp_path: Path,
    name: str = PROFILE,
    *,
    extensions: list[object] | None = None,
    command: object = None,
    bundles: list[str] | None = None,
) -> Path:
    return write_profile(
        tmp_path / "profiles",
        _document(extensions=extensions, command=command, bundles=bundles),
        name,
    )


def editor_override(
    tmp_path: Path,
    *,
    extensions: list[object] | None = None,
    command: object = None,
    bundles: list[str] | None = None,
    base: dict[str, object] | None = None,
    name: str = PROFILE,
) -> dict[str, object]:
    """The override the command prints for a profile holding the editor keys."""
    profile_file = _editor_profile(
        tmp_path, name, extensions=extensions, command=command, bundles=bundles
    )
    done = run_override(
        json.dumps(base_configuration() if base is None else base),
        settings_for(profile_file),
    )
    assert done.returncode == 0, f"profile-override failed: {done.stderr[-600:]!r}"
    assert done.stderr == "", "a good run says nothing on standard error"
    return mapping(json.loads(done.stdout))


def extensions_of(override: dict[str, object]) -> list[str]:
    """The `customizations.vscode.extensions` of the override, as strings."""
    vscode = mapping(mapping(override["customizations"])["vscode"])
    return [str(entry) for entry in sequence(vscode[_EXTENSIONS_KEY])]


def labels_of_the_build(override: dict[str, object]) -> dict[str, str]:
    """Every `--label` of the override's `runArgs`, as `key: value`."""
    found: dict[str, str] = {}
    for label in labels_of(override):
        key, separator, value = label.partition("=")
        assert separator, f"a label without a value: {label!r}"
        found[key] = value
    return found


def platform_hooks() -> str:
    """The `postAttachCommand` the committed container definition runs, read from the
    file itself: the steps a build must keep running, spelled by the build's input and
    never by a second copy here."""
    document = json.loads(
        (REPO_CONFIG_DIR / "devcontainer.json").read_text(encoding="utf-8")
    )
    assert isinstance(document, dict)
    command = document[_COMMAND_KEY]
    assert isinstance(command, str) and command, "the definition holds no command"
    assert "vscode-settings-sync.py" in command, command
    assert "resmon-disks.py" in command, command
    return command


def bundle_extension_entries() -> list[str]:
    """The extension entries the default bundles hold, in canonical order."""
    return [
        entry
        for name in _DEFAULT_BUNDLE_EXTENSION_FILES
        for entry in bundle_extensions(name)
    ]


def _label(which: str) -> Any:
    """The name of one of the labels the build stamps for what the profile declared,
    read by name so the pin survives the label's absence and its arrival alike. The
    name sits in a parameter, since a literal would have the linter rewrite this read
    into an attribute access the module cannot carry yet."""
    return getattr(containers, which)


def the_unchanged_list() -> list[str]:
    """What the override's extension list is without the profile's ids: the core's,
    then each default bundle's."""
    return [*core_extensions(), *bundle_extension_entries()]


# ---------------------------------------------------------------------------
# the schema: what the loader accepts and refuses
# ---------------------------------------------------------------------------


def test_a_profile_declaring_both_editor_fields_loads(tmp_path: Path) -> None:
    profile = load(
        tmp_path,
        _document(extensions=[_AUTOPEP8, _GITLENS], command=_A_COMMAND),
    )

    assert profile.extensions == (_AUTOPEP8, _GITLENS)
    assert profile.post_attach_command == _A_COMMAND


def test_a_profile_declaring_neither_editor_field_has_none(tmp_path: Path) -> None:
    profile = load(tmp_path, fixture_document())

    assert profile.extensions == ()
    assert profile.post_attach_command is None


def test_an_empty_extensions_list_holds_nothing(tmp_path: Path) -> None:
    profile = load(tmp_path, _document(extensions=[], command=None))

    assert profile.extensions == ()


@pytest.mark.parametrize(
    "identifier",
    [
        "ms-python.autopep8",
        _TERRAFORM,
        "ms-azuretools.vscode-containers",
        "wayou.vscode-todo-highlight",
        "streetsidesoftware.code-spell-checker",
        "a.b",
    ],
    ids=[
        "publisher with a hyphen",
        "both parts with capitals",
        "real container id",
        "real todo id",
        "a name with hyphens",
        "one letter each side",
    ],
)
def test_an_extension_id_of_two_dotted_parts_is_accepted(
    tmp_path: Path, identifier: str
) -> None:
    profile = load(tmp_path, _document(extensions=[identifier], command=None))

    assert profile.extensions == (identifier,)


@pytest.mark.parametrize(
    ("identifier", "why"),
    [
        ("nopublisher", "one part"),
        ("two.dots.here", "three parts"),
        (".leading.dot", "an empty first part"),
        ("trailing.dot.", "an empty last part"),
        ("has_underscore.no", "an underscore"),
        ("has space.x", "a space"),
        ("-ms-python.autopep8", "the exclusion mark"),
        ("", "nothing at all"),
        ("publisher.", "a dot and nothing after it"),
    ],
    ids=[
        "one part",
        "three parts",
        "an empty first part",
        "an empty last part",
        "an underscore",
        "a space",
        "the exclusion mark",
        "nothing at all",
        "a dot and nothing after it",
    ],
)
def test_an_entry_that_is_not_two_dotted_parts_is_refused_at_its_place(
    tmp_path: Path, identifier: str, why: str
) -> None:
    problems = problems_of(tmp_path, _document(extensions=[identifier], command=None))

    assert problems == (
        f"{_EXTENSIONS_KEY}[0]: is not an extension id; it is publisher.name, two "
        "parts of letters and digits with single hyphens between them and one dot "
        "between the parts, and a profile adds ids without the '-', which is how a "
        "bundle or the core excludes one",
    ), why


def test_an_entry_that_is_not_a_string_is_refused_at_its_place(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, _document(extensions=[3], command=None))

    assert problems == (f"{_EXTENSIONS_KEY}[0]: must be a string",)


def test_an_id_listed_twice_is_refused_at_the_second_place(tmp_path: Path) -> None:
    problems = problems_of(
        tmp_path, _document(extensions=[_GITLENS, _GITLENS], command=None)
    )

    assert problems == (
        f"{_EXTENSIONS_KEY}[1]: {_GITLENS!r} is listed more than once; it was first "
        f"listed as {_EXTENSIONS_KEY}[0]",
    )


def test_two_ids_that_differ_only_by_case_are_one_extension_at_the_second_place(
    tmp_path: Path,
) -> None:
    problems = problems_of(
        tmp_path, _document(extensions=[_TERRAFORM, _TERRAFORM.lower()], command=None)
    )

    assert problems == (
        f"{_EXTENSIONS_KEY}[1]: {_TERRAFORM!r} and {_TERRAFORM.lower()!r} differ only "
        "by case, and the editor treats them as one extension",
    )


def test_every_problem_of_the_list_is_in_the_one_error(tmp_path: Path) -> None:
    problems = problems_of(
        tmp_path,
        _document(
            extensions=[_A_MALFORMED_ID, _GITLENS, _GITLENS, 3],
            command=None,
        ),
    )

    assert problems == (
        f"{_EXTENSIONS_KEY}[0]: is not an extension id; it is publisher.name, two "
        "parts of letters and digits with single hyphens between them and one dot "
        "between the parts, and a profile adds ids without the '-', which is how a "
        "bundle or the core excludes one",
        f"{_EXTENSIONS_KEY}[2]: {_GITLENS!r} is listed more than once; it was first "
        f"listed as {_EXTENSIONS_KEY}[1]",
        f"{_EXTENSIONS_KEY}[3]: must be a string",
    )


def test_extensions_that_is_not_a_list_is_refused(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, _document(extensions="a.b", command=None))

    assert problems == (f"{_EXTENSIONS_KEY}: must be a list of extension ids",)


@pytest.mark.parametrize(
    ("command", "problem"),
    [
        (_GIVEN_NONE, "must be a string"),
        ("", "must not be blank"),
        ("   ", "must not be blank"),
        (f"  {_A_COMMAND}", "must not start or end with a space"),
        (f"{_A_COMMAND}  ", "must not start or end with a space"),
        (f"{_A_COMMAND}\nmake again", "must be one line of printable characters"),
        (f"{_A_COMMAND}\t--fast", "must be one line of printable characters"),
    ],
    ids=[
        "not a string",
        "empty",
        "only spaces",
        "a leading space",
        "a trailing space",
        "two lines",
        "a tab",
    ],
)
def test_a_command_that_is_not_one_printable_line_is_refused(
    tmp_path: Path, command: object, problem: str
) -> None:
    problems = problems_of(tmp_path, _document(extensions=None, command=command))

    assert problems == (f"{_COMMAND_KEY}: {problem}",)


@pytest.mark.parametrize(
    "command",
    [
        _A_COMMAND,
        "python3 -m gd_kit.profile validate --quiet",
        'echo "a quoted word" && make hello',
    ],
    ids=["plain", "with flags", "quoted and chained"],
)
def test_a_command_of_one_printable_line_is_accepted(
    tmp_path: Path, command: str
) -> None:
    profile = load(tmp_path, _document(extensions=None, command=command))

    assert profile.post_attach_command == command


def test_an_unknown_key_names_every_optional_key_of_the_schema(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), (("no_such_key",), 1)))

    assert problems == (
        "profile: unknown key 'no_such_key'; the keys are schema, engine, github, "
        "secrets, aws, claude, bundles, tool_ref, setup, extensions, "
        "postAttachCommand",
    )


# ---------------------------------------------------------------------------
# the build: what the override makes of the declarations
# ---------------------------------------------------------------------------


def test_the_profile_extensions_come_after_the_bundles(tmp_path: Path) -> None:
    """The composition: the core's list, then the bundles', then the profile's, and an
    id the core excludes is installed because the profile lists it."""
    override = editor_override(tmp_path, extensions=[_AUTOPEP8, _GITLENS])

    entries = extensions_of(override)
    kept_core = [entry for entry in core_extensions() if entry != f"-{_AUTOPEP8}"]
    assert entries == [
        *kept_core,
        *bundle_extension_entries(),
        _AUTOPEP8,
        _GITLENS,
    ], (
        "the profile's ids are the last source: an id already listed is not repeated "
        "and the core's exclusion of autopep8 yields to the profile listing it"
    )


def test_an_id_a_bundle_also_lists_is_kept_once_at_the_bundle_spelling(
    tmp_path: Path,
) -> None:
    override = editor_override(tmp_path, extensions=[_TERRAFORM.lower()])

    entries = extensions_of(override)
    assert entries == the_unchanged_list(), (
        "the bundle lists the id first, so its spelling is kept and the profile's "
        "adds nothing"
    )
    assert entries.count(_TERRAFORM) == 1


def test_a_profile_without_the_editor_fields_is_overridden_as_before(
    tmp_path: Path,
) -> None:
    """The issue's unchanged pin: no fields, no additions, no editor labels."""
    override = editor_override(tmp_path)

    assert extensions_of(override) == the_unchanged_list()
    assert _COMMAND_KEY not in override, "the base of these cases holds no command"
    stamped = labels_of_the_build(override)
    assert _label("PROFILE_EXTENSIONS_LABEL") not in stamped
    assert _label("PROFILE_COMMAND_LABEL") not in stamped


def test_the_profile_command_runs_after_the_hooks_the_definition_runs(
    tmp_path: Path,
) -> None:
    hooks = platform_hooks()
    override = editor_override(
        tmp_path,
        command=_A_COMMAND,
        base=base_configuration(postAttachCommand=hooks),
    )

    assert override[_COMMAND_KEY] == f"{hooks} && {_A_COMMAND}", (
        "the definition's own steps run first, whatever they are, and the profile's "
        "command runs after them"
    )


def test_a_base_without_a_command_gets_the_profile_command_alone(
    tmp_path: Path,
) -> None:
    override = editor_override(tmp_path, command=_A_COMMAND)

    assert override[_COMMAND_KEY] == _A_COMMAND


def test_a_base_command_passes_through_when_the_profile_declares_none(
    tmp_path: Path,
) -> None:
    hooks = platform_hooks()
    override = editor_override(
        tmp_path, base=base_configuration(postAttachCommand=hooks)
    )

    assert override[_COMMAND_KEY] == hooks


def test_a_base_command_that_is_not_one_line_is_refused_naming_it(
    tmp_path: Path,
) -> None:
    profile_file = _editor_profile(tmp_path, command=_A_COMMAND)
    done = run_override(
        json.dumps(base_configuration(postAttachCommand=["one", "two"])),
        settings_for(profile_file),
    )

    assert done.returncode != 0
    assert (
        f"`{_COMMAND_KEY}` in the configuration is not one command line" in done.stderr
    ), done.stderr
    assert "one" not in done.stderr or "two" not in done.stderr.splitlines()[-1], (
        "the refusal says what is wrong and not what the base held"
    )


def test_the_labels_carry_what_the_profile_declares(tmp_path: Path) -> None:
    override = editor_override(
        tmp_path,
        extensions=[_AUTOPEP8, _GITLENS],
        command=_A_COMMAND,
        base=base_configuration(postAttachCommand=platform_hooks()),
    )

    stamped = labels_of_the_build(override)
    assert stamped[_label("PROFILE_EXTENSIONS_LABEL")] == f"{_AUTOPEP8},{_GITLENS}"
    assert stamped[_label("PROFILE_COMMAND_LABEL")] == _A_COMMAND


def test_a_label_the_build_stamped_is_replaced_on_the_next_build(
    tmp_path: Path,
) -> None:
    override = editor_override(
        tmp_path,
        extensions=[_GITLENS],
        command=_A_COMMAND,
        base=base_configuration(
            runArgs=[
                "--label",
                f"{_label('PROFILE_EXTENSIONS_LABEL')}=stale.id",
                "--label",
                f"{_label('PROFILE_COMMAND_LABEL')}=stale command",
                "--label",
                "team=kept",
            ]
        ),
    )

    stamped = labels_of_the_build(override)
    assert stamped[_label("PROFILE_EXTENSIONS_LABEL")] == _GITLENS
    assert stamped[_label("PROFILE_COMMAND_LABEL")] == _A_COMMAND
    assert stamped["team"] == "kept", "a label the build does not own is kept"


def test_removing_the_fields_removes_what_they_added(tmp_path: Path) -> None:
    """The declarative rule: the document that holds neither key is built exactly as
    the keyless profile always was."""
    hooks = platform_hooks()
    with_fields = editor_override(
        tmp_path / "with",
        extensions=[_AUTOPEP8, _GITLENS],
        command=_A_COMMAND,
        base=base_configuration(postAttachCommand=hooks),
    )
    without = editor_override(
        tmp_path / "without", base=base_configuration(postAttachCommand=hooks)
    )

    assert _AUTOPEP8 in extensions_of(with_fields), "the additions were real"
    assert with_fields[_COMMAND_KEY] == f"{hooks} && {_A_COMMAND}"
    assert extensions_of(without) == the_unchanged_list()
    assert f"-{_AUTOPEP8}" in extensions_of(without), "the exclusion is back"
    assert without[_COMMAND_KEY] == hooks
    stamped = labels_of_the_build(without)
    assert _label("PROFILE_EXTENSIONS_LABEL") not in stamped
    assert _label("PROFILE_COMMAND_LABEL") not in stamped


# ---------------------------------------------------------------------------
# the documents
# ---------------------------------------------------------------------------


def test_the_editor_keys_example_is_valid_in_the_fixture_profile(
    tmp_path: Path,
) -> None:
    """The fence the example section shows for the two keys is a profile the loader
    accepts once it is merged into the fixture, and the loader reads back what it
    shows."""
    fences = re.findall(r"```json\n(.*?)```", _text(_PAGE), re.DOTALL)
    (example,) = [
        json.loads(block)
        for block in fences
        if _EXTENSIONS_KEY in block
        and _COMMAND_KEY in block
        and '"schema"' not in block
    ]

    profile = load(tmp_path, {**fixture_document(), **example})

    assert profile.extensions == tuple(example[_EXTENSIONS_KEY])
    assert profile.post_attach_command == example[_COMMAND_KEY]


def test_the_container_page_says_the_profile_command_runs_after_the_hooks() -> None:
    page = collapse(_text(_CONTAINER_PAGE))

    assert (
        "the override writes the definition's command, then the profile's, joined "
        "with `&&`" in page
    )


def test_the_container_page_says_where_the_profile_ids_go_in_the_merge() -> None:
    page = collapse(_text(_CONTAINER_PAGE))

    assert "then the ids of the profile's `extensions`" in page


def test_the_container_page_names_the_two_labels_a_build_stamps() -> None:
    page = collapse(_text(_CONTAINER_PAGE))

    assert _label("PROFILE_EXTENSIONS_LABEL") in page
    assert _label("PROFILE_COMMAND_LABEL") in page


def test_the_container_page_says_a_profile_extension_is_owned_by_the_profile() -> None:
    page = collapse(_text(_CONTAINER_PAGE))

    assert "owned by the profile" in page


def test_the_help_names_the_profile_extensions_and_the_command() -> None:
    done = subprocess.run(
        [sys.executable, "-m", "devcontainer_config.cli", "profile-override", "--help"],
        capture_output=True,
        text=True,
        env=child_environment({}),
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )

    help_text = collapse(done.stdout)
    assert done.returncode == 0, done.stderr[-300:]
    assert "adds the extensions the profile declares after the bundles'" in help_text
    assert "composes the profile's postAttachCommand after the base's own" in help_text
