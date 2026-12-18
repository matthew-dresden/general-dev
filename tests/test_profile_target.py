"""`make profile-check PROFILE_FILE=<path>`: the profile validator behind a make target.

The recipe only names a module, `python3 -m gd_kit.profile validate`, so the decisions live in
`gd_kit.profile`, which its own suites test. What these cases pin is the wiring: both source trees
are on `PYTHONPATH` through the one variable every target shares, a path is passed as exactly one
argument, the target refuses to run without a path, and `make help` advertises it as a host target.
The recipe is hermetic, so the behavior cases run it for real over the fixture profile.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

from conftest import _makefile_text
from profile_support import FIXTURE, FIXTURE_NAME, changed, fixture_document, write_profile
from test_makefile_contract import _phony_targets, _target_recipe_body
from test_repo_tooling_targets import _make, _python_path_from, _root

_TARGET = "profile-check"


def _dry_run_command(*args: str) -> str:
    """The command `make -n profile-check` prints last: the guard's `if` block comes first."""
    done = _make("-n", _TARGET, *args)
    assert done.returncode == 0, done.stderr
    *earlier, last = [line for line in done.stdout.splitlines() if line.strip()]
    assert earlier[0].startswith("if [ -z "), earlier
    assert earlier[-1].strip() == "fi", earlier
    assert all("printf" in line or "exit 2" in line for line in earlier[1:-1]), earlier
    return last


def test_the_target_is_phony() -> None:
    assert _TARGET in _phony_targets(_makefile_text())


def test_the_target_has_one_help_row_and_it_is_a_host_target_that_names_its_variable() -> None:
    help_recipe = _target_recipe_body(_makefile_text(), "help")

    rows = [line for line in help_recipe.splitlines() if f'row "make {_TARGET}"' in line]

    assert len(rows) == 1
    assert '"host"' in rows[0]
    assert "PROFILE_FILE" in rows[0]


def test_the_recipe_runs_the_validator_over_the_path_it_is_given() -> None:
    path = f"/nowhere/{uuid.uuid4().hex}/profile.json"

    command = _dry_run_command(f"PROFILE_FILE={path}")

    assert command.endswith(f'python3 -m gd_kit.profile validate "{path}"')


def test_a_path_with_a_space_stays_one_argument() -> None:
    path = f"/nowhere/a folder {uuid.uuid4().hex}/profile.json"

    assert _dry_run_command(f"PROFILE_FILE={path}").endswith(f'validate "{path}"')


def test_both_source_trees_are_on_the_path_the_recipe_sets() -> None:
    command = _dry_run_command("PROFILE_FILE=unused")

    directories = _python_path_from(command)

    assert directories == [
        _root() / ".claude" / "plugins" / "devcontainer" / "scripts",
        _root() / "packages" / "gd-kit" / "src",
    ]
    assert (directories[1] / "gd_kit" / "profile" / "__main__.py").is_file()


def test_the_recipe_refuses_to_run_without_a_path() -> None:
    done = _make(_TARGET, env={})

    assert done.returncode == 2
    assert "PROFILE_FILE is required" in done.stderr
    assert f"make {_TARGET} PROFILE_FILE=" in done.stderr


def test_the_recipe_refuses_an_empty_path() -> None:
    done = _make(_TARGET, "PROFILE_FILE=", env={})

    assert done.returncode == 2
    assert "PROFILE_FILE is required" in done.stderr


def test_the_fixture_profile_is_approved_through_make() -> None:
    done = _make(_TARGET, f"PROFILE_FILE={FIXTURE}")

    assert done.returncode == 0, done.stderr
    assert done.stdout == f"approved: {FIXTURE_NAME}\n"


def test_an_invalid_profile_fails_the_target_listing_every_problem(tmp_path: Path) -> None:
    document = changed(fixture_document(), (("schema",), 2), (("github", "default"), "nobody"))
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
