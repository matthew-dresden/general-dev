"""`profile-resolve`: the selection turned into the keys a build needs, or a named failure.

`PROFILE`, `GD_PROFILES_DIR` and `ENGINE` say which profile a make target acts on, where its file
is and which engine it runs on. `python3 -m devcontainer_config.cli profile-resolve` turns them into
the `KEY=VALUE` lines bash reads (the `resolve-instance` precedent), after it has checked what a
build must not start without: the profiles repository is a git repository, the name is one a path
can be built from, the profile is valid and the engine agrees with it.

The command is the contract, so the cases here run it in a child process over a real profiles
repository, with a controlled environment. What depends on what git says (the ref, the guard
against a dirty or unpushed profile) is in `tests/test_profile_select_git.py`, and the rows
`profile-list` shows are in `tests/test_profile_rows.py`.

Nothing prints a value. A profile holds names only, and the cases plant a credential-shaped
sentinel where a value could leak and assert where it may not appear.
"""

from __future__ import annotations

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


# ---------------------------------------------------------------------------
# the keys
# ---------------------------------------------------------------------------


def test_resolve_prints_every_key_for_a_local_profile(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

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


def test_the_opencode_toggles_come_from_the_profile(tmp_path: Path) -> None:
    both = changed(
        fixture_document(),
        (("opencode", "providers"), ["zai", "openrouter"]),
        (("secrets", "OPENROUTER_API_KEY"), {"source": "keychain"}),
    )
    none = changed(fixture_document(), (("opencode", "providers"), []))
    root = profiles_repo(tmp_path, {"zai-only": fixture_document(), "both": both, "none": none})

    toggles = {}
    for name in ("zai-only", "both", "none"):
        done = resolve(GD_PROFILES_DIR=str(root), PROFILE=name, FORCE="1")
        assert done.returncode == 0, done.stderr
        keys = keys_of(done.stdout)
        toggles[name] = (keys["ZAI_ENABLED"], keys["OPENROUTER_ENABLED"])

    assert toggles == {"zai-only": ("1", "0"), "both": ("1", "1"), "none": ("0", "0")}


def test_the_keys_are_a_function_of_the_selection(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    selection = {PROFILES_VARIABLE: str(root), "PROFILE": PROFILE, "FORCE": "1"}

    first = resolve(**selection)
    second = resolve(**selection)

    assert first.returncode == 0, first.stderr
    assert first.stdout == second.stdout


def test_a_relative_profiles_dir_gives_an_absoluteprofile_file(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE), folder="nested")

    done = resolve_in(root, GD_PROFILES_DIR="nested", PROFILE=PROFILE, FORCE="1")

    assert done.returncode == 0, done.stderr
    assert keys_of(done.stdout)["PROFILE_FILE"] == str(
        root / "nested" / "profiles" / PROFILE / "profile.json"
    )


def test_a_profile_folder_that_is_another_profiles_folder_is_refused(tmp_path: Path) -> None:
    """The container is named for the folder asked for, so a link to a folder of another name,
    which the loader would name for the target, is a disagreement and fails."""
    root = profiles_repo(tmp_path, valid_documents("target"))
    (root / "profiles" / "linked").symlink_to(
        root / "profiles" / "target", target_is_directory=True
    )

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE="linked", FORCE="1")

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


def test_a_missing_profile_names_the_variable_and_the_profiles_there_are(tmp_path: Path) -> None:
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

    done = resolve(GD_PROFILES_DIR=str(missing), PROFILE=PROFILE, FORCE="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert PROFILES_VARIABLE in done.stderr
    assert "is not a directory" in done.stderr


def test_a_profiles_dir_that_is_not_a_git_repository_is_refused(tmp_path: Path) -> None:
    plain = generated_root(tmp_path)
    profile_file(plain).parent.mkdir(parents=True)
    profile_file(plain).write_text(json.dumps(valid_documents(PROFILE)[PROFILE]), encoding="utf-8")

    done = resolve(GD_PROFILES_DIR=str(plain), PROFILE=PROFILE, FORCE="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert PROFILES_VARIABLE in done.stderr
    assert "not inside a git repository" in done.stderr


def test_a_profiles_dir_with_a_control_character_is_refused_before_it_can_split_a_line(
    tmp_path: Path,
) -> None:
    """The directory is printed back as PROFILE_FILE, and a newline would end that line."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    done = resolve(GD_PROFILES_DIR=f"{root}\nPROFILE=other", PROFILE=PROFILE, FORCE="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert PROFILES_VARIABLE in done.stderr
    assert "control character" in done.stderr


def test_a_missing_profiles_folder_is_a_named_failure(tmp_path: Path) -> None:
    root = generated_root(tmp_path)
    git(root.parent, "init", str(root))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert str(root / "profiles") in done.stderr


def test_unknown_profile_lists_the_available_names(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents("alpha", "beta"))
    (root / "profiles" / "empty").mkdir()
    (root / "profiles" / "Not-A-Name").mkdir()
    (root / "profiles" / "Not-A-Name" / "profile.json").write_text("{}", encoding="utf-8")

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE="gamma", FORCE="1")

    assert done.returncode == 1
    assert done.stdout == ""
    assert "no profile named 'gamma'" in done.stderr
    assert "alpha, beta" in done.stderr
    assert "empty" not in done.stderr
    assert "Not-A-Name" not in done.stderr


def test_an_unknown_profile_in_a_repository_with_none_says_so(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, {})
    (root / "profiles").mkdir()

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE="gamma", FORCE="1")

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
    """A valid profile is planted where the name would lead if a path were built from it, and the
    run is forced past the guard, so a command that built the path would succeed."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))
    planted = root / "profiles" / name / "profile.json"
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text(json.dumps(valid_documents(PROFILE)[PROFILE]), encoding="utf-8")

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=name, FORCE="1")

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

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=sentinel, FORCE="1")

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
        pytest.param({"instance": "a"}, "local", ("a", "local"), id="instance-a-on-local"),
    ],
)
def test_engine_disagreement_fails(
    tmp_path: Path, engine_field: object, engine: str, shown: tuple[str, str]
) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, engine=engine_field))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ENGINE=engine, FORCE="1")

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

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, ENGINE=engine, FORCE="1")

    assert done.returncode == 0, done.stderr
    keys = keys_of(done.stdout)
    assert (keys["ENGINE"], keys["INSTANCE"]) == (engine, instance)


def test_an_instance_profile_sets_engine_and_instance(tmp_path: Path) -> None:
    root = profiles_repo(tmp_path, valid_documents(PROFILE, engine={"instance": "remote-one"}))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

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

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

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

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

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
    """`profile-resolve` prints the name `repo.workspace_name` returns: bash and Python share it."""
    root = profiles_repo(tmp_path, valid_documents(PROFILE))

    done = resolve(GD_PROFILES_DIR=str(root), PROFILE=PROFILE, FORCE="1")

    assert done.returncode == 0, done.stderr
    assert keys_of(done.stdout)["PROJECT_NAME"] == repo.workspace_name(root) == PINNED_PROJECT_NAME
