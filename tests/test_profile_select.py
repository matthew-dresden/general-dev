"""`profile-resolve`: the selection turned into the keys a build needs, or a named
failure.

`PROFILE`, `GD_PROFILES_DIR` and `ENGINE` say which profile a make target acts on, where
its file is and which engine it runs on.
`python3 -m devcontainer_config.cli profile-resolve` turns them into the `KEY=VALUE`
lines bash reads (the `resolve-instance` precedent), after it has checked what a build
must not start without: the profiles repository is a git repository, the name is one a
path can be built from, the profile is valid and the engine agrees with it.

The command is the contract, so the cases here run it in a child process over a real
profiles repository, with a controlled environment. What depends on what git says (the
ref, the guard against a dirty or unpushed profile) is in
`tests/test_profile_select_git.py`, and the rows `profile-list` shows are in
`tests/test_profile_rows.py`.

Nothing prints a value. A profile holds names only, and the cases plant a
credential-shaped sentinel where a value could leak and assert where it may not appear.
"""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest
from devcontainer_config import containers, repo
from gitfixtures import credential_line, generated_root, rev_parse
from profile_select_support import (
    PINNED_PROJECT_NAME,
    PROFILE,
    PROFILES_VARIABLE,
    RESOLVE_KEYS,
    FakeGit,
    git,
    keys_of,
    profile_file,
    profiles_repo,
    resolve,
    resolve_in,
    select_module,
    select_with,
    valid_documents,
)
from profile_support import changed, fixture_document

CONTAINER_PREFIX = f"{PINNED_PROJECT_NAME}-"

# A release tag a profile may pin: any ref name the schema accepts will do.
TOOL_REF = "devcontainer--v2.0.0"


# ---------------------------------------------------------------------------
# the keys
# ---------------------------------------------------------------------------


def test_resolve_prints_every_key_for_a_local_profile(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 0, done.stderr
    assert done.stderr == ""
    keys = keys_of(done.stdout)
    assert list(keys) == list(RESOLVE_KEYS)
    assert keys["PROJECT_NAME"] == PINNED_PROJECT_NAME
    assert keys["PROFILE"] == PROFILE
    assert keys["PROFILE_FILE"] == str(profile_file(root))
    assert keys["PROFILE_REF"] == rev_parse(root, "HEAD")
    assert keys["ENGINE"] == "local"
    assert keys["INSTANCE"] == ""
    assert keys["CONTAINER_NAME"] == f"{CONTAINER_PREFIX}{PROFILE}"
    assert keys["WORKSPACE_VOLUME"] == f"{CONTAINER_PREFIX}{PROFILE}"
    assert keys["CLAUDE_VOLUME"] == f"{CONTAINER_PREFIX}{PROFILE}-claude"


def test_the_tool_ref_key_is_empty_without_a_tool_ref_and_the_profiles_text_with_one(
    tmp_path: Path,
) -> None:
    pinned = changed(fixture_document(), (("tool_ref",), TOOL_REF))
    root = profiles_repo(tmp_path, {"plain": fixture_document(), "pinned": pinned})

    selected = {}
    for name in ("plain", "pinned"):
        done = resolve(GD_PROFILES_DIR=str(root), PROFILE=name, ALLOW_UNSAVED="1")
        assert done.returncode == 0, done.stderr
        selected[name] = keys_of(done.stdout)

    assert selected["plain"]["TOOL_REF"] == "", (
        "a profile with no tool_ref says so with an empty value"
    )
    assert selected["pinned"]["TOOL_REF"] == TOOL_REF
    assert selected["pinned"]["PROFILE_REF"] == rev_parse(root, "HEAD"), (
        "the key for the tooling is not the key for the profile's own commit"
    )
    keys = list(selected["pinned"])
    assert keys.index("TOOL_REF") == keys.index("PROFILE_REF") + 1, (
        "it follows PROFILE_REF"
    )


def test_the_selection_prints_no_provider_toggle(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 0, done.stderr
    printed = [name for name in keys_of(done.stdout) if name.endswith("_ENABLED")]
    assert printed == [], "the profile no longer says which providers an agent may call"


def test_the_keys_are_a_function_of_the_selection(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    selection = {PROFILES_VARIABLE: str(root), "PROFILE": PROFILE, "ALLOW_UNSAVED": "1"}

    first = resolve(**selection)
    second = resolve(**selection)

    assert first.returncode == 0, first.stderr
    assert first.stdout == second.stdout


def test_a_relative_profiles_dir_gives_an_absolute_profile_file(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE), folder="nested")

    done = resolve_in(
        root, GD_PROFILES_DIR="nested", PROFILE=PROFILE, ALLOW_UNSAVED="1"
    )

    assert done.returncode == 0, done.stderr
    assert keys_of(done.stdout)["PROFILE_FILE"] == str(
        root / "nested" / "profiles" / PROFILE / "profile.json"
    )


def test_a_profile_folder_that_is_another_profiles_folder_is_refused(
    tmp_path: Path,
) -> None:
    """The container is named for the folder asked for, so a link to a folder of another
    name, which the loader would name for the target, is a disagreement and fails."""
    root = profiles_repo(tmp_path, valid_documents("target"))
    (root / "profiles" / "linked").symlink_to(
        root / "profiles" / "target", target_is_directory=True
    )

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE="linked", ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert "linked" in done.stderr
    assert "target" in done.stderr


# ---------------------------------------------------------------------------
# what must be set, and where
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, ""], ids=["unset", "empty"])
def test_missing_profiles_dir_names_the_variable(value: str | None) -> None:
    selection = {"PROFILE": PROFILE}
    if value is not None:
        selection[PROFILES_VARIABLE] = value

    done = resolve(**selection)

    assert done.returncode == 1
    assert done.stdout == ""
    assert PROFILES_VARIABLE in done.stderr
    assert f"export {PROFILES_VARIABLE}=" in done.stderr
    assert "git repository" in done.stderr


def test_a_missing_profile_names_the_variable_and_the_profiles_there_are(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha", "beta"))

    done = resolve(GD_PROFILES_DIR=str(root))

    assert done.returncode == 1
    assert done.stdout == ""
    assert "PROFILE is not set" in done.stderr
    assert "PROFILE=<name>" in done.stderr
    assert "alpha" in done.stderr
    assert "beta" in done.stderr


def test_both_missing_variables_are_named_in_one_failure() -> None:
    done = resolve()

    assert done.returncode == 1
    assert done.stdout == ""
    assert "PROFILE is not set" in done.stderr
    assert f"{PROFILES_VARIABLE} is not set" in done.stderr


def test_a_profiles_dir_that_is_not_a_directory_is_refused(tmp_path: Path) -> None:
    missing = tmp_path / "nowhere"

    done = resolve(GD_PROFILES_DIR=str(missing), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert PROFILES_VARIABLE in done.stderr
    assert "is not a directory" in done.stderr


def test_a_profiles_dir_that_is_not_a_git_repository_is_refused(tmp_path: Path) -> None:
    plain = generated_root(tmp_path)
    profile_file(plain).parent.mkdir(parents=True)
    profile_file(plain).write_text(
        json.dumps(valid_documents(PROFILE)[PROFILE]), encoding="utf-8"
    )

    done = resolve(GD_PROFILES_DIR=str(plain), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert PROFILES_VARIABLE in done.stderr
    assert "not inside a git repository" in done.stderr


def test_a_profiles_dir_with_a_control_character_is_refused_before_it_can_split_a_line(
    tmp_path: Path,
) -> None:
    """The directory is printed back as PROFILE_FILE, and a newline would end that
    line."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    done = resolve(
        GD_PROFILES_DIR=f"{root}\nPROFILE=other", PROFILE=PROFILE, ALLOW_UNSAVED="1"
    )

    assert done.returncode == 1
    assert done.stdout == ""
    assert PROFILES_VARIABLE in done.stderr
    assert "control character" in done.stderr


def test_a_missing_profiles_folder_is_a_named_failure(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    git(root.parent, "init", str(root))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert str(root / "profiles") in done.stderr


def test_unknown_profile_lists_the_available_names(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha", "beta"))
    (root / "profiles" / "empty").mkdir()
    (root / "profiles" / "Not-A-Name").mkdir()
    (root / "profiles" / "Not-A-Name" / "profile.json").write_text(
        "{}", encoding="utf-8"
    )

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE="gamma", ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert "no profile named 'gamma'" in done.stderr
    assert "alpha, beta" in done.stderr
    assert "empty" not in done.stderr
    assert "Not-A-Name" not in done.stderr


def test_an_unknown_profile_in_a_repository_with_none_says_so(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, {})
    (root / "profiles").mkdir()

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE="gamma", ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert "no profile named 'gamma'" in done.stderr
    assert "holds no profile" in done.stderr


# ---------------------------------------------------------------------------
# the name
# ---------------------------------------------------------------------------

BAD_NAMES = ["../x", "a/b", "Upper", "repo", "-x", "x-", "x--y", "a b", "x\ny"]


@pytest.mark.parametrize("name", BAD_NAMES)
def test_names_outside_the_grammar_are_refused_before_a_path_is_built(
    tmp_path: Path, name: str
) -> None:
    """A valid profile is planted where the name would lead if a path were built from
    it, and the run is forced past the guard, so a command that built the path would
    succeed."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    planted = root / "profiles" / name / "profile.json"
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text(json.dumps(valid_documents(PROFILE)[PROFILE]), encoding="utf-8")

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=name, ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert "PROFILE" in done.stderr
    assert repr(name) in done.stderr
    assert "profile.json" not in done.stderr
    assert "available" not in done.stderr.lower()


@pytest.mark.parametrize("name", BAD_NAMES)
def test_a_refused_name_starts_no_git_and_reads_no_directory(name: str) -> None:
    fake = FakeGit()
    never = f"/nowhere/{PINNED_PROJECT_NAME}"

    with pytest.raises(select_module().ProfileSelectError) as raised:
        select_with(never, fake, profile=name)

    assert fake.calls == []
    assert "is not a directory" not in str(raised.value)


def test_a_credential_shaped_name_is_not_repeated(tmp_path: Path) -> None:
    sentinel = credential_line().split("=", 1)[1].strip()
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=sentinel, ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert "PROFILE" in done.stderr
    assert sentinel not in done.stdout
    assert sentinel not in done.stderr


# ---------------------------------------------------------------------------
# the engine
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("engine_field", "engine", "shown"),
    [
        pytest.param("local", "ci", ("local", "ci"), id="local-profile-on-ci"),
        pytest.param({"instance": "a"}, "b", ("a", "b"), id="instance-a-on-b"),
        pytest.param(
            {"instance": "a"}, "local", ("a", "local"), id="instance-a-on-local"
        ),
    ],
)
def test_engine_disagreement_fails(
    tmp_path: Path, engine_field: object, engine: str, shown: tuple[str, str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, engine=engine_field))

    done = resolve(
        GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ENGINE=engine, ALLOW_UNSAVED="1"
    )

    assert done.returncode == 1
    assert done.stdout == ""
    assert "ENGINE" in done.stderr
    for value in shown:
        assert repr(value) in done.stderr


@pytest.mark.parametrize(
    ("engine_field", "engine", "instance"),
    [
        pytest.param("local", "local", "", id="local-names-itself"),
        pytest.param({"instance": "a"}, "a", "a", id="instance-names-itself"),
    ],
)
def test_an_engine_that_agrees_with_the_profile_passes(
    tmp_path: Path, engine_field: object, engine: str, instance: str
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, engine=engine_field))

    done = resolve(
        GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ENGINE=engine, ALLOW_UNSAVED="1"
    )

    assert done.returncode == 0, done.stderr
    keys = keys_of(done.stdout)
    assert (keys["ENGINE"], keys["INSTANCE"]) == (engine, instance)


def test_an_instance_profile_sets_engine_and_instance(tmp_path: Path) -> None:
    root = profiles_repo(
        tmp_path, valid_documents(PROFILE, engine={"instance": "remote-one"})
    )

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 0, done.stderr
    keys = keys_of(done.stdout)
    assert keys["ENGINE"] == "remote-one"
    assert keys["INSTANCE"] == "remote-one"


def test_an_invalid_profile_fails_with_every_problem_listed(tmp_path: Path) -> None:
    document = changed(
        fixture_document(),
        (("schema",), 2),
        (("github", "default"), "nobody"),
        (("claude", "provider"), "magic"),
    )
    root = profiles_repo(tmp_path, {PROFILE: document})

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert done.stdout == ""
    lines = done.stderr.splitlines()
    assert len(lines) >= 3
    assert all(line.startswith("ERROR: ") for line in lines)
    assert all(str(profile_file(root)) in line for line in lines)
    for needle in ("schema", "github.default", "claude.provider"):
        assert any(needle in line for line in lines), needle


def test_a_credential_in_a_profile_field_is_not_repeated(tmp_path: Path) -> None:
    sentinel = credential_line().split("=", 1)[1].strip()
    document = changed(
        fixture_document(), (("github", "accounts", "personal-user", "name"), sentinel)
    )
    root = profiles_repo(tmp_path, {PROFILE: document})

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 1
    assert sentinel not in done.stdout
    assert sentinel not in done.stderr


# ---------------------------------------------------------------------------
# the pinned name
# ---------------------------------------------------------------------------


def test_project_name_is_pinned(tmp_path: Path) -> None:
    roots = [generated_root(tmp_path), generated_root(tmp_path), Path("/")]

    assert {repo.workspace_name(root) for root in roots} == {PINNED_PROJECT_NAME}
    assert {containers.project_label(root) for root in roots} == {
        f"label=devcontainer.project={PINNED_PROJECT_NAME}"
    }
    assert {repo.container_workspace(root) for root in roots} == {
        f"/workspaces/{PINNED_PROJECT_NAME}"
    }


def test_the_command_prints_the_one_pinned_definition(tmp_path: Path) -> None:
    """`profile-resolve` prints the name `repo.workspace_name` returns: bash and Python
    share it."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ALLOW_UNSAVED="1")

    assert done.returncode == 0, done.stderr
    assert (
        keys_of(done.stdout)["PROJECT_NAME"]
        == repo.workspace_name(root)
        == PINNED_PROJECT_NAME
    )


# ---------------------------------------------------------------------------
# the same decisions, called in this process
#
# The cases above run the command in a child process, which says what a make target
# sees. A child is not measured by the coverage gate, and it cannot take a fake git, so
# the branches of the decision are driven here through `resolve` itself, with the fake.
# ---------------------------------------------------------------------------


def _refusal(root: Path | str, **selection: object) -> str:
    """The message `resolve` refuses with, given the selection; the fake git finds a
    clean repo."""
    arguments: dict[str, object] = {
        "profile": PROFILE,
        "engine": None,
        "allow_unsaved": True,
    }
    arguments.update(selection)
    with pytest.raises(select_module().ProfileSelectError) as raised:
        select_module().resolve(profiles_dir=str(root), runner=FakeGit(), **arguments)
    return str(raised.value)


def test_a_selection_is_printed_as_one_line_per_key(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, engine={"instance": "far"}))

    selection = select_with(root, FakeGit(), allow_unsaved=True)
    text = select_module().render(selection)

    assert text.endswith("\n")
    assert [line.partition("=")[0] for line in text.splitlines()] == list(RESOLVE_KEYS)
    assert "INSTANCE=far\n" in text
    assert f"PROFILE_FILE={profile_file(root)}\n" in text


def test_nothing_set_is_reported_whole(tmp_path: Path) -> None:
    with pytest.raises(select_module().ProfileSelectError) as raised:
        select_module().resolve(
            profiles_dir=None,
            profile=None,
            engine=None,
            allow_unsaved=False,
            runner=FakeGit(),
        )

    message = str(raised.value)
    assert f"{PROFILES_VARIABLE} is not set" in message
    assert "PROFILE is not set" in message


def test_a_profiles_dir_with_a_control_character_is_refused() -> None:
    assert "control character" in _refusal("/profiles\nPROFILE=other")


def test_a_profiles_dir_that_is_not_a_directory_is_refused_in_process(
    tmp_path: Path,
) -> None:
    message = _refusal(tmp_path / "nowhere")

    assert PROFILES_VARIABLE in message
    assert "is not a directory" in message


def test_an_unknown_profile_lists_the_ones_there_are_in_process(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha", "beta"))

    message = _refusal(root, profile="gamma")

    assert "no profile named 'gamma'" in message
    assert "Available profiles: alpha, beta" in message


def test_an_unknown_profile_in_a_repository_with_no_profiles_folder_says_so(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, {})

    message = _refusal(root, profile="gamma")

    assert str(root / "profiles") in message
    assert "holds no profile.json yet" in message


def test_a_missing_profile_lists_the_ones_there_are_in_process(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha"))

    message = _refusal(root, profile=None)

    assert "PROFILE is not set" in message
    assert "Available profiles: alpha" in message


@pytest.mark.parametrize(
    ("engine_field", "engine", "needles"),
    [
        pytest.param(
            "local", "ci", ("the local engine", "'local'", "'ci'"), id="local"
        ),
        pytest.param(
            {"instance": "a"},
            "b",
            ("the remote instance 'a'", "'b'", "Unset ENGINE"),
            id="instance",
        ),
    ],
)
def test_an_engine_that_disagrees_names_both_in_process(
    tmp_path: Path, engine_field: object, engine: str, needles: tuple[str, ...]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, engine=engine_field))

    message = _refusal(root, engine=engine)

    for needle in needles:
        assert needle in message, needle


def test_the_engine_the_profile_names_is_accepted_and_selected(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, engine={"instance": "far"}))

    selection = select_with(root, FakeGit(), engine="far", allow_unsaved=True)

    assert (selection.engine, selection.instance) == ("far", "far")


def test_a_link_to_a_folder_of_another_name_is_refused_in_process(
    tmp_path: Path,
) -> None:
    root = profiles_repo(tmp_path, valid_documents("target"))
    (root / "profiles" / "linked").symlink_to(
        root / "profiles" / "target", target_is_directory=True
    )

    message = _refusal(root, profile="linked")

    assert "'linked'" in message
    assert "'target'" in message


def test_an_invalid_profile_raises_the_error_that_lists_every_problem(
    tmp_path: Path,
) -> None:
    document = changed(
        fixture_document(), (("schema",), 2), (("claude", "provider"), "magic")
    )
    root = profiles_repo(tmp_path, {PROFILE: document})
    kit = importlib.import_module("gd_kit.profile")

    with pytest.raises(kit.ProfileError) as raised:
        select_with(root, FakeGit(), allow_unsaved=True)

    assert len(raised.value.problems) >= 2


def test_the_profiles_a_directory_holds_are_listed_by_name(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("beta", "alpha"))
    (root / "profiles" / "no-file").mkdir()
    (root / "profiles" / "Not-A-Name").mkdir()
    (root / "profiles" / "Not-A-Name" / "profile.json").write_text(
        "{}", encoding="utf-8"
    )
    (root / "profiles" / "README.md").write_text("not a profile\n", encoding="utf-8")

    assert select_module().known_profiles(str(root)) == ("alpha", "beta")


@pytest.mark.parametrize("profiles_dir", [None, ""])
def test_listing_profiles_needs_the_variable(profiles_dir: str | None) -> None:
    with pytest.raises(select_module().ProfileSelectError, match=PROFILES_VARIABLE):
        select_module().known_profiles(profiles_dir)


def test_listing_profiles_needs_a_directory_with_a_profiles_folder(
    tmp_path: Path,
) -> None:
    with pytest.raises(select_module().ProfileSelectError, match="is not a directory"):
        select_module().known_profiles(str(tmp_path / "nowhere"))
    with pytest.raises(select_module().ProfileSelectError, match="does not exist"):
        select_module().known_profiles(str(generated_root(tmp_path)))


# ---------------------------------------------------------------------------
# the environment a make target gives
# ---------------------------------------------------------------------------


def _set_selection_environment(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    engine: str | None = None,
    allow_unsaved: str | None = None,
    allow_unpushed: str | None = None,
) -> None:
    """The variables a make target gives, with `engine`, `allow_unsaved` and
    `allow_unpushed` unset when None."""
    monkeypatch.setenv(PROFILES_VARIABLE, str(root))
    monkeypatch.setenv("PROFILE", PROFILE)
    for name, value in (
        ("ENGINE", engine),
        ("ALLOW_UNSAVED", allow_unsaved),
        ("ALLOW_UNPUSHED", allow_unpushed),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)


def test_the_selection_is_read_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    _set_selection_environment(monkeypatch, root, engine="local", allow_unsaved="1")

    selection = select_module().resolve_from_environment(FakeGit())

    assert selection.profile == PROFILE
    assert selection.profile_file == profile_file(root)


@pytest.mark.parametrize(
    ("allow_unsaved", "guard_runs"),
    [
        ("1", False),
        (None, True),
        ("", True),
        ("0", True),
        ("true", True),
        ("yes", True),
    ],
)
def test_allow_unsaved_skips_the_guard_only_when_it_is_exactly_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_unsaved: str | None,
    guard_runs: bool,
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    _set_selection_environment(monkeypatch, root, allow_unsaved=allow_unsaved)
    fake = FakeGit()

    select_module().resolve_from_environment(fake)

    assert bool(fake.ran("status")) is guard_runs


@pytest.mark.parametrize(
    "value", ["1", "0", "true", ""], ids=["1", "0", "true", "empty"]
)
def test_allow_unpushed_never_skips_the_profile_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    """The destructive override is not the profile guard's: only `ALLOW_UNSAVED=1`
    skips it, so a forced clean or rebuild cannot slip an unsaved profile past a
    selection."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    _set_selection_environment(monkeypatch, root, allow_unpushed=value)
    fake = FakeGit()

    select_module().resolve_from_environment(fake)

    assert fake.ran("status") != [], "the guard ran"


def test_an_engine_in_the_environment_must_agree_with_the_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    _set_selection_environment(monkeypatch, root, engine="elsewhere", allow_unsaved="1")

    with pytest.raises(select_module().ProfileSelectError, match="elsewhere"):
        select_module().resolve_from_environment(FakeGit())


def test_the_profiles_are_listed_from_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = profiles_repo(tmp_path, valid_documents("beta", "alpha"))
    monkeypatch.setenv(PROFILES_VARIABLE, str(root))

    assert select_module().known_profiles_from_environment() == ("alpha", "beta")


def test_listing_from_the_environment_needs_the_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(PROFILES_VARIABLE, raising=False)

    with pytest.raises(select_module().ProfileSelectError, match=PROFILES_VARIABLE):
        select_module().known_profiles_from_environment()
