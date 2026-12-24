"""`make profile-check PROFILE_FILE=<path>`: the profile validator behind a make target.

The recipe only names a module, `python3 -m gd_kit.profile validate`, so the decisions
live in `gd_kit.profile`, which its own suites test. What these cases pin is the wiring:
both source trees are on `PYTHONPATH` through the one variable every target shares, the
path reaches the command through the environment and never through shell text, so no
character of a path can be read as shell syntax, the command itself refuses a missing or
empty path, and `make help` advertises it as a host target. The recipe only reads one
file, so the behavior cases run it over the fixture profile.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

from conftest import _makefile_text
from profile_support import (
    FIXTURE,
    FIXTURE_NAME,
    changed,
    fixture_document,
    write_profile,
)
from test_makefile_contract import _phony_targets, _target_recipe_body
from test_repo_tooling_targets import _make, _python_path_from, _root

_TARGET = "profile-check"


def _dry_run_command(*args: str) -> str:
    """The one command `make -n profile-check` prints: a recipe that grew a step fails
    here."""
    done = _make("-n", _TARGET, *args)
    assert done.returncode == 0, done.stderr
    *earlier, last = [line for line in done.stdout.splitlines() if line.strip()]
    assert earlier == [], (
        f"make -n {_TARGET} printed more than its one command: {earlier}"
    )
    return last


def test_the_target_is_phony() -> None:
    assert _TARGET in _phony_targets(_makefile_text())


def test_the_target_has_one_help_row_and_is_a_host_target_naming_its_variable() -> None:
    help_recipe = _target_recipe_body(_makefile_text(), "help")

    rows = [
        line for line in help_recipe.splitlines() if f'row "make {_TARGET}"' in line
    ]

    assert len(rows) == 1
    assert '"host"' in rows[0]
    assert "PROFILE_FILE" in rows[0]


def test_the_recipe_runs_the_validator_over_the_path_in_the_environment() -> None:
    path = f"/nowhere/{uuid.uuid4().hex}/profile.json"

    command = _dry_run_command(f"PROFILE_FILE={path}")

    assert command.endswith(
        "python3 -m gd_kit.profile validate --path-env PROFILE_FILE"
    )
    assert path not in command


def test_the_recipe_text_holds_no_expansion_of_the_path_and_no_guard_of_its_own() -> (
    None
):
    recipe = _target_recipe_body(_makefile_text(), _TARGET)

    assert "$(PROFILE_FILE)" not in recipe
    assert "${PROFILE_FILE}" not in recipe
    assert "if [ -z" not in recipe
    assert "--path-env PROFILE_FILE" in recipe


def test_a_path_with_shell_syntax_in_it_is_one_path_and_runs_nothing(
    tmp_path: Path,
) -> None:
    """The path goes in the environment, which make passes on verbatim. On the command
    line make would expand a dollar sign itself, which is why the recipe never expands
    the variable."""
    sentinel = f"ran-{uuid.uuid4().hex}"
    folder = f"a folder $(touch {sentinel}) `touch {sentinel}` ' \" ; touch {sentinel}"
    profile = tmp_path / folder / "demo" / "profile.json"
    profile.parent.mkdir(parents=True)
    profile.write_text(FIXTURE.read_text(encoding="utf-8"), encoding="utf-8")

    try:
        done = _make(_TARGET, env={"PROFILE_FILE": str(profile)})
        ran = (_root() / sentinel).exists()
    finally:
        (_root() / sentinel).unlink(missing_ok=True)

    assert done.returncode == 0, done.stderr
    assert done.stdout == "approved: demo\n"
    assert not ran


def test_both_source_trees_are_on_the_path_the_recipe_sets() -> None:
    command = _dry_run_command("PROFILE_FILE=unused")

    directories = _python_path_from(command)

    assert directories == [
        _root() / ".claude" / "plugins" / "devcontainer" / "scripts",
        _root() / "packages" / "gd-kit" / "src",
    ]
    assert (directories[1] / "gd_kit" / "profile" / "__main__.py").is_file()


def test_the_command_refuses_to_run_without_a_path() -> None:
    done = _make(_TARGET, env={})

    assert done.returncode == 2
    assert "ERROR: the environment variable PROFILE_FILE is not set" in done.stderr
    assert done.stdout == ""


def test_the_command_refuses_an_empty_path() -> None:
    done = _make(_TARGET, "PROFILE_FILE=", env={})

    assert done.returncode == 2
    assert "ERROR: the environment variable PROFILE_FILE is empty" in done.stderr


def test_a_file_that_cannot_be_read_fails_the_target_with_the_cause(
    tmp_path: Path,
) -> None:
    done = _make(_TARGET, f"PROFILE_FILE={tmp_path / 'demo' / 'profile.json'}")

    assert done.returncode != 0
    assert "cannot read the file" in done.stderr


def test_the_fixture_profile_is_approved_through_make() -> None:
    done = _make(_TARGET, f"PROFILE_FILE={FIXTURE}")

    assert done.returncode == 0, done.stderr
    assert done.stdout == f"approved: {FIXTURE_NAME}\n"


def test_an_invalid_profile_fails_the_target_listing_every_problem(
    tmp_path: Path,
) -> None:
    document = changed(
        fixture_document(), (("schema",), 2), (("github", "default"), "nobody")
    )
    path = write_profile(tmp_path, document)

    done = _make(_TARGET, f"PROFILE_FILE={path}")

    assert done.returncode != 0
    errors = re.findall(r"^ERROR: .*$", done.stderr, re.MULTILINE)
    assert len(errors) >= 2
    assert any("github.default" in line for line in errors)
    assert "approved" not in done.stdout


def test_a_skill_names_the_target_so_the_roster_still_covers_every_target() -> None:
    skills = sorted((_root() / ".agents" / "skills").glob("*/SKILL.md"))

    holders = [
        skill.parent.name
        for skill in skills
        if f"make {_TARGET} PROFILE_FILE=" in skill.read_text(encoding="utf-8")
    ]

    assert holders, f"no skill drives `make {_TARGET} PROFILE_FILE=<path>`"
