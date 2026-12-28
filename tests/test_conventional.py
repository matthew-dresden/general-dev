"""`gd_kit.conventional`: which pull request titles are approved, and their releases.

The `pr-title` check runs this module's command on every pull request, and the release
reads the same rules from the subjects merged since the last tag, so a title the check
approves is exactly a title the release can act on. The cases take each type from
`TYPES` and each limit from `MAX_TITLE_LENGTH`, so the table follows the module rather
than a copy of it.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from devcontainer_config import repo
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit import conventional
from gd_kit.conventional import (
    MAX_TITLE_LENGTH,
    TYPES,
    Level,
    Title,
    parse_title,
    release_level,
    title_errors,
)
from markdown_blocks import collapse

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "CONVENTIONAL_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

_ENV = "PR_TITLE_UNDER_TEST"

# ---------------------------------------------------------------------------
# parse_title
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", TYPES)
def test_every_approved_type_parses(kind: str) -> None:
    assert parse_title(f"{kind}: do the thing") == Title(
        type=kind, scope=None, breaking=False, description="do the thing"
    )


def test_the_types_and_the_limit_are_the_ones_the_documentation_promises() -> None:
    """docs/skills.md tells authors which titles merge; the module must accept exactly
    those."""
    root = repo.find_root(Path(__file__).resolve().parent)
    documented = (root / "docs" / "skills.md").read_text(encoding="utf-8")
    # The document wraps at 80 columns, so a list item spans several lines; a top-level
    # item starts at column 0 with "- ", and its whitespace is collapsed before the
    # phrases are read.
    items = [collapse(item) for item in re.split(r"\n(?=- )", documented)]
    (sentence,) = [item for item in items if "with the type one of" in item]
    listed = sentence.split("with the type one of", 1)[1].split(". ", 1)[0]
    assert tuple(re.findall(r"`([a-z]+)`", listed)) == TYPES
    assert f"at most {MAX_TITLE_LENGTH} characters" in sentence


def test_a_scope_and_a_breaking_mark_are_taken_apart() -> None:
    assert parse_title("feat(release.v2/tags-x)!: tag from the title") == Title(
        type="feat",
        scope="release.v2/tags-x",
        breaking=True,
        description="tag from the title",
    )


@pytest.mark.parametrize(
    "title",
    [
        pytest.param("", id="empty"),
        pytest.param("update the docs", id="no-prefix"),
        pytest.param("feature: add a thing", id="unknown-type"),
        pytest.param("Feat: add a thing", id="capitalized-type"),
        pytest.param("feat:add a thing", id="no-space-after-colon"),
        pytest.param("feat: ", id="empty-description"),
        pytest.param("feat:  leading space", id="description-starts-with-space"),
        pytest.param("feat add a thing", id="no-colon"),
        pytest.param("feat(): add a thing", id="empty-scope"),
        pytest.param("feat(Scope): add a thing", id="uppercase-scope"),
        pytest.param("feat(two words): add a thing", id="scope-with-space"),
        pytest.param("feat!(scope): add a thing", id="mark-before-scope"),
        pytest.param(" feat: add a thing", id="leading-space"),
        pytest.param("Merge branch 'main' into topic", id="git-merge-subject"),
    ],
)
def test_a_title_without_an_approved_prefix_does_not_parse(title: str) -> None:
    assert parse_title(title) is None


@pytest.mark.parametrize(
    ("title", "level"),
    [
        pytest.param("feat: a", Level.MINOR, id="feat-is-minor"),
        pytest.param("fix: a", Level.PATCH, id="fix-is-patch"),
        pytest.param("chore(deps): a", Level.PATCH, id="other-types-are-patch"),
        pytest.param("fix!: a", Level.MAJOR, id="breaking-fix-is-major"),
        pytest.param("feat(x)!: a", Level.MAJOR, id="breaking-feat-is-major"),
    ],
)
def test_each_title_makes_its_release_level(title: str, level: Level) -> None:
    parsed = parse_title(title)
    assert parsed is not None
    assert parsed.level is level


# ---------------------------------------------------------------------------
# title_errors
# ---------------------------------------------------------------------------


def test_an_approved_title_at_the_length_limit_has_no_errors() -> None:
    prefix = "feat: "
    title = prefix + "x" * (MAX_TITLE_LENGTH - len(prefix))
    assert len(title) == MAX_TITLE_LENGTH
    assert title_errors(title) == []


def test_one_character_over_the_limit_is_an_error_naming_both_lengths() -> None:
    prefix = "feat: "
    title = prefix + "x" * (MAX_TITLE_LENGTH + 1 - len(prefix))
    assert title_errors(title) == [
        f"the title is {MAX_TITLE_LENGTH + 1} characters; the limit is "
        f"{MAX_TITLE_LENGTH}"
    ]


def test_an_unapproved_title_names_itself_and_every_approved_type() -> None:
    (error,) = title_errors("update the docs")
    assert error.startswith("'update the docs' does not start with an approved prefix")
    assert ", ".join(TYPES) in error


def test_a_long_unapproved_title_reports_both_problems() -> None:
    errors = title_errors("x" * (MAX_TITLE_LENGTH + 1))
    assert len(errors) == 2
    assert "approved prefix" in errors[0]
    assert "the limit is" in errors[1]


# ---------------------------------------------------------------------------
# release_level
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("subjects", "level"),
    [
        pytest.param([], None, id="nothing-merged"),
        pytest.param(["Initial commit", "wip"], None, id="nothing-approved"),
        pytest.param(["docs: a", "fix: b"], Level.PATCH, id="patches-only"),
        pytest.param(["fix: a", "feat: b", "docs: c"], Level.MINOR, id="a-feat-wins"),
        pytest.param(["feat: a", "fix!: b", "wip"], Level.MAJOR, id="a-break-wins"),
        pytest.param(["wip", "ci: a"], Level.PATCH, id="unapproved-are-skipped"),
    ],
)
def test_the_release_level_is_the_highest_among_approved_subjects(
    subjects: list[str], level: Level | None
) -> None:
    assert release_level(subjects) is level


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def test_main_approves_a_title_and_names_its_release(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = conventional.main(["--title-env", _ENV], env={_ENV: "feat(release): tag it"})
    captured = capsys.readouterr()
    assert code == 0
    assert (
        captured.out.strip()
        == "approved: 'feat(release): tag it' makes a minor release"
    )
    assert captured.err == ""


def test_main_refuses_an_unapproved_title_on_stderr(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = conventional.main(["--title-env", _ENV], env={_ENV: "Update stuff"})
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err.startswith(
        "ERROR: 'Update stuff' does not start with an approved prefix"
    )


def test_main_reports_every_error_for_a_title(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = conventional.main(
        ["--title-env", _ENV], env={_ENV: "x" * (MAX_TITLE_LENGTH + 1)}
    )
    assert code == 1
    assert capsys.readouterr().err.count("ERROR: ") == 2


def test_main_refuses_an_approved_prefix_that_runs_over_the_limit(
    capsys: pytest.CaptureFixture[str],
) -> None:
    prefix = "fix: "
    title = prefix + "x" * (MAX_TITLE_LENGTH + 1 - len(prefix))
    assert conventional.main(["--title-env", _ENV], env={_ENV: title}) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.strip() == (
        f"ERROR: the title is {MAX_TITLE_LENGTH + 1} characters; the limit is "
        f"{MAX_TITLE_LENGTH}"
    )


def test_main_fails_when_the_variable_is_not_set(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert conventional.main(["--title-env", _ENV], env={}) == 1
    assert (
        capsys.readouterr().err.strip()
        == f"ERROR: the environment variable {_ENV} is not set"
    )


def test_main_requires_the_variable_name() -> None:
    with pytest.raises(SystemExit) as raised:
        conventional.main([], env={})
    assert raised.value.code == 2


@pytest.mark.parametrize(
    ("title", "code"),
    [
        pytest.param("fix: a $(touch pwned) `touch pwned`", 0, id="approved"),
        pytest.param("$(touch pwned)", 1, id="refused"),
    ],
)
def test_the_module_runs_as_a_command_and_treats_the_title_as_text(
    tmp_path: Path, title: str, code: int
) -> None:
    """The workflow's one call; a title holding shell syntax is only ever read, never
    run."""
    source = Path(conventional.__file__).resolve().parent.parent
    done = subprocess.run(
        [sys.executable, "-m", "gd_kit.conventional", "--title-env", _ENV],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(source), _ENV: title},
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert done.returncode == code, done.stderr
    assert not (tmp_path / "pwned").exists()
