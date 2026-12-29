"""The per-profile setup hook: the schema field, the state slot, and the documents.

A profile may name a setup script that sits beside its `profile.json`, and the push
delivers that script into the container and runs it there, after everything postCreate
did, the project script included. This suite holds the pins of that behavior in the
order the layers are built:

- the schema pins: `setup` is optional, names a path inside the profile folder, and is
  refused in every shape that is not one;
- the state pins: the desired state carries the declared name as a slot, and a
  difference lists the script as added or removed by that slot, and lists nothing when
  the two sides agree;
- the document pins: the profile page names the field and the rules, and the container
  page says once where in the chain the hook runs.

The delivery, the run, the changed pin and the removal pins are in the sections below
them, and read the container the way every push suite does, through
`profile_push_support`.

The path of the delivered copy and the item name are literals here, as the container
paths in `profile_push_support` are: each is one design fact of this unit, and the code
constants that carry them are read back by the cases that assert the delivery, so a
constant and its pin cannot drift apart silently. The `setup` field itself is read by
name (`_setup_of`), so this suite type-checks while the field is still absent and keeps
type-checking once it exists.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config import repo
from devcontainer_config.profile_state import DIFFERS
from devcontainer_config.profile_verify import UNDECLARED
from gd_kit.profile import (
    Diff,
    Entry,
    Profile,
    State,
    desired_state,
    diff,
    parse_profile,
)
from markdown_blocks import collapse
from profile_push_support import (
    PROJECT,
    ContainerCall,
    FakeContainer,
    FakeMac,
    PushReported,
    VerifyReported,
    a_container,
    a_mac,
    module,
    nothing_observed,
)
from profile_support import (
    TEMPLATES,
    changed,
    fixture_document,
    mentioning,
    problems_of,
    profile_module,
    write_profile,
)
from refusal_support import raised_error, refused_link
from token_samples_support import a_github_token

# The name the example profile gives its script, the one place the delivered copy lands
# in the container, home-relative like every managed file, the item a report names, and
# the item a difference and an undeclared finding name.
SETUP_NAME = "profile-setup.sh"
SETUP_PATH = ".config/devcontainer/profile-setup.sh"
SETUP_ITEM = "profile setup script"
SETUP_ENTRY = ("setup", "script")
SETUP_DIFF_ITEM = " ".join(SETUP_ENTRY)

_ROOT = Path(__file__).resolve().parent.parent
_PROFILES_PAGE = _ROOT / "docs" / "profiles.md"
_CONTAINER_PAGE = _ROOT / "docs" / "devcontainer.md"


def _a_profile_with_setup(name: str = SETUP_NAME) -> Profile:
    """The fixture profile with `setup` naming `name` beside its file."""
    return parse_profile(changed(fixture_document(), (("setup",), name)), name="demo")


def _bare_profile() -> Profile:
    """The fixture profile, which names no script."""
    return parse_profile(fixture_document(), name="demo")


def _setup_of(profile: Profile) -> Any:
    """The profile's `setup` field, read by name so the pin survives the field's
    absence and its arrival alike. The name sits in a local, since a literal would
    have the linter rewrite this read into an attribute access the field cannot
    carry yet."""
    field = "setup"
    return getattr(profile, field)


def _setup_slot_of(state: State) -> Any:
    """The state's `setup` slot, read by name as `_setup_of` reads the field."""
    field = "setup"
    return getattr(state, field)


def _desired(profile: Profile) -> State:
    return desired_state(profile)


# ---------------------------------------------------------------------------
# the schema
# ---------------------------------------------------------------------------


def test_the_field_names_the_script_beside_profile_json() -> None:
    assert _setup_of(_a_profile_with_setup()) == SETUP_NAME


def test_a_profile_that_names_no_script_has_none() -> None:
    assert _setup_of(_bare_profile()) is None


@pytest.mark.parametrize(
    ("value", "said"),
    [
        ("/x.sh", "profile folder"),
        ("a//b.sh", "profile folder"),
        ("./x.sh", "profile folder"),
        ("a/./b.sh", "profile folder"),
        ("../x.sh", "profile folder"),
        ("a/../b.sh", "profile folder"),
        ("x.sh/", "profile folder"),
        ("", "profile folder"),
        ("a\nb", "profile folder"),
        (3, "must be a string"),
        (None, "must be a string"),
    ],
)
def test_a_value_that_is_not_a_path_in_the_profile_folder_is_refused(
    tmp_path: Path, value: object, said: str
) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), (("setup",), value)))

    assert mentioning(problems, "setup", said) != []


def test_the_folder_root_is_not_a_path_in_the_folder(tmp_path: Path) -> None:
    problems = problems_of(tmp_path, changed(fixture_document(), (("setup",), "/")))

    assert mentioning(problems, "setup", "profile folder") != []


def test_a_value_that_looks_like_a_credential_is_refused_as_one(
    tmp_path: Path,
) -> None:
    problems = problems_of(
        tmp_path, changed(fixture_document(), (("setup",), a_github_token("ghp_")))
    )

    assert mentioning(problems, "credential") != []


# ---------------------------------------------------------------------------
# the state
# ---------------------------------------------------------------------------


def test_the_desired_state_holds_the_declared_name() -> None:
    assert _setup_slot_of(_desired(_a_profile_with_setup())) == SETUP_NAME
    assert _setup_slot_of(_desired(_bare_profile())) is None


def test_the_sections_hold_the_setup_slot() -> None:
    from gd_kit.profile import SECTIONS

    assert "setup" in SECTIONS


def test_the_difference_lists_the_script_added() -> None:
    found = diff(_desired(_a_profile_with_setup()), _desired(_bare_profile()))

    assert Entry(*SETUP_ENTRY) in found.added
    assert not found.is_empty


def test_the_difference_lists_the_script_removed() -> None:
    found = diff(_desired(_bare_profile()), _desired(_a_profile_with_setup()))

    assert Entry(*SETUP_ENTRY) in found.removed


def test_two_sides_that_agree_list_nothing() -> None:
    found = diff(_desired(_a_profile_with_setup()), _desired(_a_profile_with_setup()))

    assert found.is_empty


def test_the_entry_reads_as_the_item_a_report_names() -> None:
    assert Entry(*SETUP_ENTRY).label == "setup script"


# ---------------------------------------------------------------------------
# the documents
# ---------------------------------------------------------------------------


def _squashed(path: Path) -> str:
    """The text of `path`, collapsed, so a fragment a paragraph wraps across is
    still found. The one collapse is `markdown_blocks.collapse`, which every
    document-reading suite shares."""
    return collapse(path.read_text(encoding="utf-8"))


def test_the_profile_page_names_the_field_as_optional() -> None:
    assert "`setup`: Optional." in _PROFILES_PAGE.read_text(encoding="utf-8")


def test_the_profile_page_has_a_setup_section() -> None:
    text = _PROFILES_PAGE.read_text(encoding="utf-8")

    assert re.search(r"^### `setup`$", text, re.MULTILINE)


def test_the_profile_page_names_the_container_path_and_the_run() -> None:
    text = _squashed(_PROFILES_PAGE)

    assert SETUP_PATH in text, "where the delivered copy lands"
    assert SETUP_ITEM in text, "the item the push, the diff and verify name"
    assert "runs it as the container user" in text


def test_the_container_page_says_where_in_the_chain_the_hook_runs() -> None:
    text = _squashed(_CONTAINER_PAGE)

    assert "setup script" in text
    assert "after the project script" in text, "the order the issue asks about"


# ---------------------------------------------------------------------------
# the push: delivery, run, replacement, removal
# ---------------------------------------------------------------------------

# The script a profile folder holds in these cases. It writes a marker into the home
# folder of whatever runs it and records what the environment carried, so a case can
# read back that the run happened, that it ran as the container user with the
# container's own home, and that it saw the shell.env a push sources for it.
_SETUP_SCRIPT = 'printf "%s %s\\n" setup-ran "$PROFILE_SETUP_SAW" > "$HOME/setup-ran"\n'
# What shell.env exports in the container these cases build, so the marker says the run
# sourced it.
_SHELLENV_EXPORT = "PROFILE_SETUP_SAW"
_SHELLENV_VALUE = "shell-env-sourced"

# The workspace folder of the container, where the build leaves shell.env, composed the
# way the code composes it.
_WORKSPACE = f"/workspaces/{repo.PROJECT_NAME}"


def _a_profile_folder(
    tmp_path: Path,
    *,
    setup: str | None = SETUP_NAME,
    script: str = _SETUP_SCRIPT,
) -> tuple[Profile, Path]:
    """A profile folder with its file and, when `setup` names one, the script beside
    it, and the `Profile` loaded from it."""
    document = fixture_document()
    if setup is not None:
        document = changed(document, (("setup",), setup))
    root = tmp_path / "profiles"
    write_profile(root, document, name="demo")
    if setup is not None:
        (root / "demo" / setup).write_text(script, encoding="utf-8")
    return profile_module().load_profile(root / "demo" / "profile.json"), root / "demo"


def _a_container_with_shell_env(root: Path, values: Mapping[str, str]) -> FakeContainer:
    """A container whose workspace holds the shell.env a build leaves there."""
    container = a_container(root, values)
    workspace = container.path(f"{_WORKSPACE}/shell.env")
    workspace.parent.mkdir(parents=True, exist_ok=True)
    workspace.write_text(f"export {_SHELLENV_EXPORT}='{_SHELLENV_VALUE}'\n", "utf-8")
    return container


def _push(
    profile: Profile, container: FakeContainer, mac: FakeMac, profile_dir: Path
) -> PushReported:
    report: PushReported = module("profile_push").push(
        profile,
        templates_dir=TEMPLATES,
        keychain_project=PROJECT,
        container=container,
        mac=mac,
        profile_dir=profile_dir,
        workspace=_WORKSPACE,
    )
    return report


def _verify(
    profile: Profile, container: FakeContainer, profile_dir: Path
) -> VerifyReported:
    report: VerifyReported = module("profile_verify").verify(
        profile, templates_dir=TEMPLATES, container=container, profile_dir=profile_dir
    )
    return report


def _diff(profile: Profile, container: FakeContainer, profile_dir: Path) -> Diff:
    difference: Diff = module("profile_push").diff_profile(
        profile, templates_dir=TEMPLATES, container=container, profile_dir=profile_dir
    )
    return difference


def _run_calls(container: FakeContainer) -> list[ContainerCall]:
    """The calls that run the delivered script: each is a `bash -c` whose script names
    the delivered copy."""
    return [
        call
        for call in container.calls
        if call.argv[:2] == ("bash", "-c") and SETUP_PATH in call.argv[2]
    ]


def _write_positions(container: FakeContainer) -> list[int]:
    return [
        position
        for position, call in enumerate(container.calls)
        if call.argv[3:4] == ("write",)
    ]


def test_the_push_delivers_the_script_and_runs_it_once_as_the_container_user(
    tmp_path: Path,
) -> None:
    profile, folder = _a_profile_folder(tmp_path)
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)

    report = _push(profile, container, mac, folder)

    assert container.path(SETUP_PATH).read_text(encoding="utf-8") == _SETUP_SCRIPT
    assert container.mode(SETUP_PATH) == 0o755, "runnable by the container user"
    (run,) = _run_calls(container)
    assert run.root is False, "the container user runs it, not root"
    marker = container.path("setup-ran").read_text(encoding="utf-8")
    assert marker == f"setup-ran {_SHELLENV_VALUE}\n", (
        "the run wrote the marker, and saw the shell.env the run sources"
    )
    assert f"ran {SETUP_ITEM}" in report.lines()


def test_the_run_is_the_last_thing_the_push_acts_on(tmp_path: Path) -> None:
    """The order pin: the hook runs after every write, never before the declarative
    state it belongs to is in place."""
    profile, folder = _a_profile_folder(tmp_path)
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)

    _push(profile, container, mac, folder)

    run_position = container.calls.index(_run_calls(container)[0])
    assert _write_positions(container) != []
    assert all(position < run_position for position in _write_positions(container))


def test_verify_names_the_delivered_file_and_its_mode(tmp_path: Path) -> None:
    profile, folder = _a_profile_folder(tmp_path)
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)

    _push(profile, container, mac, folder)
    assert _verify(profile, container, folder).ok

    container.path(SETUP_PATH).chmod(0o644)
    found = [
        (finding.item, finding.problem)
        for finding in _verify(profile, container, folder).findings
    ]

    assert [item for item, _ in found if item == SETUP_ITEM] != []
    assert any("mode" in problem for item, problem in found if item == SETUP_ITEM)


def test_a_second_push_replaces_the_copy_and_runs_the_new_script(
    tmp_path: Path,
) -> None:
    profile, folder = _a_profile_folder(tmp_path)
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)
    _push(profile, container, mac, folder)
    (folder / SETUP_NAME).write_text(
        'printf "%s\\n" setup-ran-v2 > "$HOME/setup-ran"\n', encoding="utf-8"
    )

    stale = _diff(profile, container, folder)
    assert [entry.label for entry in stale.changed] == [SETUP_DIFF_ITEM]
    assert stale.added == () and stale.removed == ()

    _push(profile, container, mac, folder)

    assert "setup-ran-v2" in container.path("setup-ran").read_text(encoding="utf-8")
    assert (
        container.path(SETUP_PATH).read_text(encoding="utf-8")
        == 'printf "%s\\n" setup-ran-v2 > "$HOME/setup-ran"\n'
    )
    assert len(_run_calls(container)) == 2


def test_dropping_the_field_removes_the_delivered_copy_and_runs_nothing(
    tmp_path: Path,
) -> None:
    with_script, folder = _a_profile_folder(tmp_path)
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)
    _push(with_script, container, mac, folder)
    container.path("setup-ran").unlink()
    runs_before = len(_run_calls(container))

    # Before the removing push, verify names the copy the profile no longer declares.
    dropped_profile = parse_profile(fixture_document(), name="demo")
    found = [
        (finding.item, finding.problem)
        for finding in _verify(dropped_profile, container, folder).findings
    ]
    assert (SETUP_DIFF_ITEM, UNDECLARED) in found

    report = _push(dropped_profile, container, mac, folder)

    assert not container.path(SETUP_PATH).exists()
    assert len(_run_calls(container)) == runs_before, "the removing push runs nothing"
    assert f"removed {SETUP_ITEM}" in report.lines()


def test_a_profile_without_a_script_delivers_none_and_runs_nothing(
    tmp_path: Path,
) -> None:
    profile = _bare_profile()
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)

    report = _push(profile, container, mac, tmp_path / "profiles")

    assert not container.path(SETUP_PATH).exists()
    assert _run_calls(container) == []
    assert "setup-ran" not in [path.name for path in container.home.iterdir()]
    assert not any(line.startswith("ran") for line in report.lines())


def test_a_script_that_fails_stops_the_push_naming_the_item(tmp_path: Path) -> None:
    profile, folder = _a_profile_folder(
        tmp_path, script="echo the hook failed >&2\nexit 3\n"
    )
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)

    with pytest.raises(module("profile_push").PushError) as raised:
        _push(profile, container, mac, folder)

    assert SETUP_ITEM in str(raised.value)
    assert "exit 3" in str(raised.value)


def test_a_folder_that_lacks_the_script_stops_the_push_before_it_writes(
    tmp_path: Path,
) -> None:
    profile, folder = _a_profile_folder(tmp_path)
    (folder / SETUP_NAME).unlink()
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)

    with pytest.raises(module("profile_push").PushError) as raised:
        _push(profile, container, mac, folder)

    assert SETUP_NAME in str(raised.value), "the missing file is named"
    assert _write_positions(container) == [], "nothing was written"


# ---------------------------------------------------------------------------
# the state the collector reads back
# ---------------------------------------------------------------------------


def _collected(
    profile: Profile, container: FakeContainer, setup_text: str | None
) -> State:
    settings = module("profile_push").settings_for(profile, TEMPLATES)
    state: State = module("profile_state").collect(
        profile, container, settings, setup_text=setup_text
    )
    return state


def test_the_collector_reads_the_delivered_copy_into_the_slot(tmp_path: Path) -> None:
    """A copy that is the profile's script holds the declared name; a copy that is not,
    including one a profile without a script left behind, holds the collector's
    marker."""
    profile, folder = _a_profile_folder(tmp_path)
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)
    _push(profile, container, mac, folder)

    matching = _collected(profile, container, _SETUP_SCRIPT)
    assert _setup_slot_of(matching) == SETUP_NAME

    stale = _collected(profile, container, "echo other\n")
    assert _setup_slot_of(stale) == DIFFERS

    bare = _collected(_bare_profile(), container, None)
    assert _setup_slot_of(bare) == DIFFERS


def test_a_container_without_the_copy_holds_no_slot(tmp_path: Path) -> None:
    profile = _bare_profile()
    mac, values = a_mac()
    container = _a_container_with_shell_env(tmp_path / "container", values)

    assert _setup_slot_of(_collected(profile, container, None)) is None


# ---------------------------------------------------------------------------
# readiness: what make profile-validate asks of the profile folder
# ---------------------------------------------------------------------------


def _checked(profile: Profile, folder: Path, mac: FakeMac) -> Any:
    readiness: Any = module("profile_ready").check(
        profile, mac, committed=True, profile_dir=folder
    )
    return readiness


def test_readiness_asks_for_the_script_and_names_its_fix(tmp_path: Path) -> None:
    profile, folder = _a_profile_folder(tmp_path)
    mac, _ = a_mac()

    ready = _checked(profile, folder, mac)

    assert SETUP_ITEM in ready.ready

    (folder / SETUP_NAME).unlink()
    missing = _checked(profile, folder, mac)
    (hit,) = [item for item in missing.missing if item.item == SETUP_ITEM]
    assert SETUP_NAME in hit.problem
    assert SETUP_NAME in hit.fix


def test_readiness_refuses_an_empty_or_unreadable_script(tmp_path: Path) -> None:
    profile, folder = _a_profile_folder(tmp_path, script="")
    mac, _ = a_mac()

    (hit,) = [
        item
        for item in _checked(profile, folder, mac).missing
        if item.item == SETUP_ITEM
    ]
    assert "empty" in hit.problem or "no text" in hit.problem

    (folder / SETUP_NAME).write_bytes(b"\xff\xfe not text\n")
    unreadable = [
        item
        for item in _checked(profile, folder, mac).missing
        if item.item == SETUP_ITEM
    ]
    assert len(unreadable) == 1 and "UTF-8" in unreadable[0].problem


# ---------------------------------------------------------------------------
# the documents of the push
# ---------------------------------------------------------------------------


def test_the_profile_page_states_the_run_and_the_removal() -> None:
    text = _squashed(_PROFILES_PAGE)

    assert f"`ran {SETUP_ITEM}`" in text, (
        "the report line, exactly as the push prints it"
    )
    assert "removes the delivered copy" in text, "the declarative removal"
    assert "travels on standard input" in text, "no value on a command line"


# ---------------------------------------------------------------------------
# the superseded seam: the gitignored per-user file, its example and its sourcing
# ---------------------------------------------------------------------------


def test_no_devcontainer_file_names_the_superseded_seam() -> None:
    """The example file and the sourcing branch are gone, read from the one file that
    names them so this test spells none of it. The repository-wide scan of
    `tests/test_superseded_references.py` covers every tracked file; this one names the
    folder the seam lived in, so a reintroduction there fails here first, naming the
    file and the line."""
    from superseded_terms import load_terms

    folder = _ROOT / ".devcontainer"
    held = [
        (path.relative_to(_ROOT), hit)
        for path in sorted(folder.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
        for term in load_terms()
        for hit in term.lines_in(path.read_text(encoding="utf-8", errors="replace"))
    ]

    assert held == []


def test_the_gitignore_ignores_no_setup_file() -> None:
    """The per-developer identity and secrets block keeps its two entries and gains
    none: a file the push delivers has no gitignored twin."""
    from superseded_terms import load_terms

    text = (_ROOT / ".gitignore").read_text(encoding="utf-8")

    assert [hit for term in load_terms() for hit in term.lines_in(text)] == []
    assert ".claude/settings.local.json" in text


# ---------------------------------------------------------------------------
# the last refusals of the read, the plan, the compare and the check
# ---------------------------------------------------------------------------


def _setup_hits(profile: Profile, folder: Path, mac: FakeMac) -> list[Any]:
    """The one missing item of the setup script, from a check of the folder."""
    return [
        item
        for item in _checked(profile, folder, mac).missing
        if item.item == SETUP_ITEM
    ]


def test_a_push_without_the_profile_folder_names_its_read_site() -> None:
    push = module("profile_push")
    profile = _a_profile_with_setup()

    error = raised_error(lambda: push.setup_for(profile, None), push.PushError)

    assert "give the push the profile folder" in str(error)
    assert SETUP_NAME in str(error)


def test_a_setup_script_that_is_not_text_stops_the_read_naming_the_file(
    tmp_path: Path,
) -> None:
    push = module("profile_push")
    profile, folder = _a_profile_folder(tmp_path)
    (folder / SETUP_NAME).write_bytes(b"\xff\xfe not text\n")

    error = raised_error(lambda: push.setup_for(profile, folder), push.PushError)

    assert "not UTF-8 text" in str(error)
    assert str(folder / SETUP_NAME) in str(error)


def test_a_plan_without_the_script_text_or_a_workspace_is_refused() -> None:
    """A profile that names a script plans nothing without both the text to
    deliver and the folder to run it in, whatever the container holds."""
    push = module("profile_push")
    profile = _a_profile_with_setup()

    error = raised_error(
        lambda: push.plan(profile, nothing_observed(), "{}\n", PROJECT),
        push.PushError,
    )

    assert "give the push the profile folder" in str(error)
    assert "the workspace folder" in str(error)


def test_a_setup_compare_that_neither_matches_nor_differs_is_an_error(
    tmp_path: Path,
) -> None:
    """The delivered copy is compared through `sh -c cmp`; a compare that ends
    any other way is a failure of the container, not an answer about the
    script, and the collect says so with what the container said."""
    import subprocess as subprocess_module

    profile, folder = _a_profile_folder(tmp_path)
    mac, values = a_mac()
    inner = a_container(tmp_path / "container", values)
    _push(profile, inner, mac, folder)
    state_module = module("profile_state")

    def broken_compare(
        argv: list[str] | tuple[str, ...],
        stdin: str | None = None,
        *,
        root: bool = False,
    ) -> Any:
        if argv[0] == "sh" and "cmp" in " ".join(argv):
            return subprocess_module.CompletedProcess(
                list(argv), 2, "", "cmp: Input/output error\n"
            )
        return inner(argv, stdin, root=root)

    settings = module("profile_push").settings_for(profile, TEMPLATES)
    with pytest.raises(state_module.CollectError, match="Input/output error"):
        state_module.collect(
            profile, broken_compare, settings, setup_text=_SETUP_SCRIPT
        )


def test_readiness_refuses_a_script_that_is_a_folder(tmp_path: Path) -> None:
    profile, folder = _a_profile_folder(tmp_path)
    mac, _ = a_mac()
    script = folder / SETUP_NAME
    script.unlink()
    script.mkdir()

    (hit,) = _setup_hits(profile, folder, mac)
    assert "folder, not a file" in hit.problem


def test_readiness_names_a_script_the_disk_refuses(tmp_path: Path) -> None:
    """A symbolic link whose look-up the disk refuses is not a missing script
    and not an answer either: the check says what it could not read."""
    profile, folder = _a_profile_folder(tmp_path)
    mac, _ = a_mac()
    (folder / SETUP_NAME).unlink()
    refused_link(folder / SETUP_NAME)

    (hit,) = _setup_hits(profile, folder, mac)
    assert "cannot be read" in hit.problem


def test_the_check_refuses_a_profile_that_names_a_script_with_no_folder() -> None:
    ready = module("profile_ready")
    profile = _a_profile_with_setup()

    error = raised_error(
        lambda: ready.probes(profile, committed=True), ready.ReadinessError
    )

    assert "give the check the profile folder" in str(error)
    assert SETUP_NAME in str(error)
