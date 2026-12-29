"""`gd_kit.semver`: versions, the latest tag for a prefix, the next version, and the
path filter.

The version arithmetic and the name grammar are pure and are driven from tables. The tag
and history questions run real git against a temporary repository, because what they
promise is what git answers: the newest tag for one prefix chosen by value while other
prefixes and other tag forms are ignored, and a commit count narrowed by include and
exclude pathspecs. A fake runner covers the command lines and each failing command.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.conventional import Level
from gd_kit.executables import resolve_executable
from gd_kit.runner import CommandError, subprocess_runner
from gd_kit.semver import (
    INITIAL_VERSION,
    NAME_GRAMMAR,
    NO_PATH_FILTER,
    PathFilter,
    Release,
    SemverError,
    bump,
    format_version,
    latest_release,
    name_problem,
    next_release,
    parse_version,
    series_prefix,
    subjects_since,
    validate_name,
    validate_prefix,
    version_of,
)
from gitfixtures import commit_text, generated_root, init_repo
from release_fakes import FakeRunner
from signed_commit_support import (
    OUTPUT_SETTINGS,
    commit_signed,
    set_output_setting,
    signing_key,
    verify_with,
)

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "SEMVER_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

PREFIX = "sample--v"
LATEST = f"{PREFIX}0.3.0"
EXCLUDE = ":(exclude)"
# What the history walk is told, ahead of the revisions, so that the settings of the
# person who runs it do not change what it prints.
PLAIN_LOG = ["--no-show-signature", "--no-decorate", "--no-color"]


def _tag(root: Path, name: str) -> None:
    subprocess.run(
        [resolve_executable("git"), "-C", str(root), "tag", name],
        check=True,
        capture_output=True,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )


def _repo_with_commits(tmp_path: Path, commits: list[tuple[str, str]]) -> Path:
    """A repository holding one commit per `(path, subject)`, oldest first."""
    root = generated_root(tmp_path)
    init_repo(root)
    for path, subject in commits:
        commit_text(root, path, f"{subject}\n", subject)
    return root


# ---------------------------------------------------------------------------
# versions
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "numbers"),
    [
        pytest.param("0.0.0", (0, 0, 0), id="zero"),
        pytest.param("1.2.3", (1, 2, 3), id="plain"),
        pytest.param("10.20.30", (10, 20, 30), id="multi-digit"),
    ],
)
def test_a_semver_text_is_its_three_numbers(
    text: str, numbers: tuple[int, int, int]
) -> None:
    assert parse_version(text) == numbers
    assert format_version(numbers) == text


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="empty"),
        pytest.param("1.2", id="two-parts"),
        pytest.param("1.2.3.4", id="four-parts"),
        pytest.param("1.2.3-rc1", id="pre-release"),
        pytest.param("1.2.3+build", id="build-metadata"),
        pytest.param("01.2.3", id="leading-zero"),
        pytest.param("v1.2.3", id="v-prefix"),
        pytest.param("1.2.x", id="not-a-number"),
        pytest.param("1.2.3\n", id="trailing-newline"),
        pytest.param(" 1.2.3", id="leading-space"),
    ],
)
def test_a_text_that_is_not_strict_semver_has_no_version(text: str) -> None:
    assert parse_version(text) is None


@pytest.mark.parametrize(
    ("tag", "version"),
    [
        pytest.param(f"{PREFIX}1.2.3", (1, 2, 3), id="a release of the series"),
        pytest.param(
            f"{PREFIX}0.10.0", (0, 10, 0), id="a version that is newer by value"
        ),
        pytest.param(f"{PREFIX}1.2.3-rc1", None, id="a pre-release"),
        pytest.param(f"{PREFIX}1.2", None, id="two parts"),
        pytest.param(f"{PREFIX}01.2.3", None, id="a leading zero"),
        pytest.param(f"{PREFIX}1.2.3.4", None, id="four parts"),
        pytest.param(f"other-{PREFIX}1.2.3", None, id="the prefix in the middle"),
        pytest.param("core--v1.2.3", None, id="another series"),
        pytest.param("1.2.3", None, id="no prefix"),
        pytest.param(PREFIX, None, id="the prefix alone"),
    ],
)
def test_a_tag_is_a_release_of_a_series_only_as_its_prefix_and_a_strict_version(
    tag: str, version: tuple[int, int, int] | None
) -> None:
    assert version_of(tag, PREFIX) == version


@pytest.mark.parametrize(
    ("tag", "prefix"),
    [
        pytest.param("devcontainer--v2.0.0", "devcontainer--v", id="the floor tag"),
        pytest.param(
            "app-v10.0.0", "app-v", id="the shortest prefix of a multi-digit version"
        ),
        pytest.param(
            "a/b.c_d-v0.0.1", "a/b.c_d-v", id="every character a prefix may hold"
        ),
        pytest.param("v1.2.3", "v", id="a one letter prefix"),
    ],
)
def test_the_prefix_of_a_release_tag_is_the_text_before_its_version(
    tag: str, prefix: str
) -> None:
    assert series_prefix(tag) == prefix
    assert version_of(tag, series_prefix(tag)) is not None


@pytest.mark.parametrize(
    "tag",
    [
        pytest.param("", id="empty"),
        pytest.param("1.2.3", id="a version alone"),
        pytest.param("app-v1.2", id="two parts"),
        pytest.param("app-v1.2.3-rc1", id="a pre-release"),
        pytest.param("app-v01.2.3", id="a leading zero"),
        pytest.param("app-v1.2.3.4", id="four parts, whose prefix would end in a dot"),
        pytest.param("app*-v1.2.3", id="a glob character in the prefix"),
    ],
)
def test_a_tag_that_is_not_a_prefix_and_a_version_has_no_series_prefix(
    tag: str,
) -> None:
    with pytest.raises(SemverError, match="ERROR: "):
        series_prefix(tag)


@pytest.mark.parametrize(
    ("level", "after"),
    [(Level.PATCH, (1, 4, 8)), (Level.MINOR, (1, 5, 0)), (Level.MAJOR, (2, 0, 0))],
)
def test_bump_moves_one_part_and_resets_the_parts_below_it(
    level: Level, after: tuple[int, int, int]
) -> None:
    assert bump((1, 4, 7), level) == after


def test_the_release_tag_and_version_are_spelled_from_the_prefix_and_the_numbers() -> (
    None
):
    release = Release(PREFIX, (0, 12, 3))
    assert release.version == "0.12.3"
    assert release.tag == f"{PREFIX}0.12.3"


@pytest.mark.parametrize(
    ("subjects", "after"),
    [
        pytest.param(["fix: a", "docs: b"], (0, 3, 1), id="patch"),
        pytest.param(["fix: a", "feat: b"], (0, 4, 0), id="minor"),
        pytest.param(["feat: a", "refactor!: b"], (1, 0, 0), id="major"),
    ],
)
def test_next_release_follows_the_highest_title_since_the_last(
    subjects: list[str], after: tuple[int, int, int]
) -> None:
    assert next_release(PREFIX, Release(PREFIX, (0, 3, 0)), subjects) == Release(
        PREFIX, after
    )


def test_the_first_release_is_the_initial_version_whatever_the_level() -> None:
    assert next_release(PREFIX, None, ["feat!: a"]) == Release(PREFIX, INITIAL_VERSION)


@pytest.mark.parametrize("subjects", [[], ["wip", "Update README.md"]])
def test_no_approved_title_is_no_release(subjects: list[str]) -> None:
    assert next_release(PREFIX, Release(PREFIX, (0, 3, 0)), subjects) is None
    assert next_release(PREFIX, None, subjects) is None


# ---------------------------------------------------------------------------
# the tag prefix and the name grammar
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "prefix",
    ["v", "devcontainer--v", "profiles-demo--v", "a/b.c_d-v", "app-", "app-1-", "a/"],
)
def test_a_plain_prefix_is_accepted_and_returned(prefix: str) -> None:
    assert validate_prefix(prefix) == prefix


@pytest.mark.parametrize(
    "prefix",
    [
        pytest.param("", id="empty"),
        pytest.param("a*", id="glob-star"),
        pytest.param("a?", id="glob-question"),
        pytest.param("a[b", id="glob-bracket"),
        pytest.param("a b", id="space"),
        pytest.param("-v", id="leading-hyphen"),
        pytest.param("a\n", id="newline"),
        pytest.param("app1", id="ends-in-a-digit"),
        pytest.param("app-1", id="ends-in-a-digit-after-a-hyphen"),
        pytest.param("v1.", id="ends-in-a-dot"),
    ],
)
def test_a_prefix_git_would_read_as_a_pattern_or_an_option_is_refused(
    prefix: str,
) -> None:
    with pytest.raises(SemverError, match="tag prefix"):
        validate_prefix(prefix)


def test_a_prefix_ending_where_a_version_could_begin_is_refused_with_a_reason() -> None:
    """`app` and `app1` would both claim the tag `app10.0.0`: version 10.0.0 or `app1`
    0.0.0."""
    with pytest.raises(SemverError, match="digit or a dot"):
        validate_prefix("app1")


def test_a_prefix_that_extends_another_with_a_digit_is_its_own_series(
    tmp_path: Path,
) -> None:
    root = generated_root(tmp_path)
    init_repo(root)
    commit_text(root, "a.txt", "a\n", "feat: a")
    for tag in ("app-1.0.0", "app-2.0.0", "app-1-3.0.0", "app-1-4.1.0", "app-10.0.0"):
        _tag(root, tag)

    shorter = latest_release(subprocess_runner, root, "app-")
    longer = latest_release(subprocess_runner, root, "app-1-")

    assert shorter == Release("app-", (10, 0, 0))
    assert longer == Release("app-1-", (4, 1, 0))


def test_a_release_refuses_an_unusable_prefix() -> None:
    with pytest.raises(SemverError, match="tag prefix"):
        Release("a*", (1, 0, 0))


@pytest.mark.parametrize(
    "name", ["a", "demo", "demo-2", "0", "9lives", "a-b-c", "a-0-b"]
)
def test_a_name_in_the_grammar_is_accepted_and_returned(name: str) -> None:
    assert validate_name(name, reserved=frozenset()) == name


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("", id="empty"),
        pytest.param("-a", id="leading-hyphen"),
        pytest.param("A", id="uppercase"),
        pytest.param("a_b", id="underscore"),
        pytest.param("a b", id="space"),
        pytest.param("a/b", id="slash"),
        pytest.param("a.b", id="dot"),
        pytest.param("\u00e9", id="non-ascii"),
        pytest.param("demo\n", id="trailing-newline"),
        pytest.param("a-", id="trailing-hyphen"),
        pytest.param("a--b", id="doubled-hyphen"),
        pytest.param("-", id="only-a-hyphen"),
        pytest.param("a-b-", id="trailing-hyphen-after-a-segment"),
    ],
)
def test_a_name_outside_the_grammar_is_refused_with_the_grammar_named(
    name: str,
) -> None:
    with pytest.raises(SemverError, match=re.escape(NAME_GRAMMAR)):
        validate_name(name, reserved=frozenset())


@pytest.mark.parametrize("name", ["a", "demo-2", "9lives"])
def test_a_name_in_the_grammar_has_no_problem(name: str) -> None:
    assert name_problem(name, reserved=frozenset()) is None


@pytest.mark.parametrize("name", ["", "A", "a--b", "a-", "demo\n"])
def test_a_name_outside_the_grammar_has_a_problem_that_names_the_grammar(
    name: str,
) -> None:
    problem = name_problem(name, reserved=frozenset())

    assert problem is not None
    assert NAME_GRAMMAR in problem
    assert not problem.startswith("ERROR")


def test_a_reserved_name_has_a_problem_that_lists_the_reserved_words() -> None:
    problem = name_problem("shared", reserved=frozenset({"shared", "tools"}))

    assert problem is not None
    assert "reserved" in problem
    assert "shared, tools" in problem


def test_validate_name_raises_the_problem_name_problem_reports() -> None:
    reserved = frozenset({"shared"})
    problem = name_problem("shared", reserved=reserved)

    with pytest.raises(SemverError) as raised:
        validate_name("shared", reserved=reserved)

    assert str(raised.value) == f"ERROR: {problem}"


def test_the_name_grammar_is_the_one_the_plugin_name_rule_always_was() -> None:
    assert NAME_GRAMMAR == "[a-z0-9]+(-[a-z0-9]+)*"


def test_a_reserved_name_is_refused_and_the_reserved_words_are_listed() -> None:
    reserved = frozenset({"shared", "tools"})
    with pytest.raises(SemverError, match="reserved") as raised:
        validate_name("shared", reserved=reserved)
    assert "shared" in str(raised.value) and "tools" in str(raised.value)


def test_a_name_is_reserved_only_by_the_words_the_caller_supplies() -> None:
    assert validate_name("shared", reserved=frozenset({"tools"})) == "shared"


def test_the_reserved_words_are_compared_to_the_whole_name_only() -> None:
    assert validate_name("shared-2", reserved=frozenset({"shared"})) == "shared-2"


# ---------------------------------------------------------------------------
# the path filter
# ---------------------------------------------------------------------------


def test_no_filter_names_no_pathspec() -> None:
    assert PathFilter().pathspecs() == ()


def test_an_include_filter_names_its_includes() -> None:
    assert PathFilter(include=("profiles/demo/",)).pathspecs() == ("profiles/demo/",)


def test_includes_come_before_excludes_in_the_order_given() -> None:
    path_filter = PathFilter(
        include=(".", "docs/"), exclude=(f"{EXCLUDE}profiles/", f"{EXCLUDE}tests/")
    )
    assert path_filter.pathspecs() == (
        ".",
        "docs/",
        f"{EXCLUDE}profiles/",
        f"{EXCLUDE}tests/",
    )


def test_an_exclude_without_an_include_is_refused_so_the_scope_is_never_implied() -> (
    None
):
    with pytest.raises(SemverError, match="needs at least one include"):
        PathFilter(exclude=(f"{EXCLUDE}profiles/",))


def test_an_exclude_that_is_not_an_exclusion_pathspec_is_refused() -> None:
    with pytest.raises(SemverError, match="exclusion pathspec"):
        PathFilter(include=(".",), exclude=("profiles/",))


# Every spelling of an exclusion git reads, apart from the one the filter writes itself.
_OTHER_EXCLUSION_SPELLINGS = (":!profiles/", ":^profiles/", ":(top,exclude)profiles/")


@pytest.mark.parametrize(
    "spec",
    [
        pytest.param(f"{EXCLUDE}profiles/", id="exclude-long-form"),
        *(
            pytest.param(spec, id=f"exclude-{spec[:12]}")
            for spec in _OTHER_EXCLUSION_SPELLINGS
        ),
        pytest.param(":(top)profiles/", id="top-magic"),
        pytest.param(":/profiles/", id="top-short-form"),
        pytest.param(":(glob)profiles/*", id="glob-magic"),
        pytest.param(":", id="bare-colon"),
    ],
)
def test_an_include_that_starts_with_a_colon_is_refused_as_pathspec_magic(
    spec: str,
) -> None:
    with pytest.raises(SemverError, match="pathspec magic"):
        PathFilter(include=(spec,))


@pytest.mark.parametrize(
    "spec",
    [
        pytest.param(spec, id=f"exclude-{spec[:12]}")
        for spec in _OTHER_EXCLUSION_SPELLINGS
    ]
    + [
        pytest.param(EXCLUDE, id="bare-exclude"),
        pytest.param(f"{EXCLUDE}   ", id="exclude-of-a-blank-path"),
        pytest.param(f"{EXCLUDE}\nprofiles/", id="exclude-then-newline"),
        pytest.param(f" {EXCLUDE}profiles/", id="leading-space"),
        pytest.param(":(exclude,top)profiles/", id="exclude-with-another-magic"),
        pytest.param(":(EXCLUDE)profiles/", id="uppercase"),
    ],
)
def test_an_exclude_must_be_exactly_the_exclusion_form_over_a_non_blank_path(
    spec: str,
) -> None:
    with pytest.raises(SemverError, match="exclusion pathspec"):
        PathFilter(include=(".",), exclude=(spec,))


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_blank_pathspec_is_refused(blank: str) -> None:
    with pytest.raises(SemverError, match="blank"):
        PathFilter(include=(blank,))
    with pytest.raises(SemverError, match="blank"):
        PathFilter(include=(".",), exclude=(blank,))


# ---------------------------------------------------------------------------
# the latest release for a prefix: real git
# ---------------------------------------------------------------------------


def test_the_newest_release_is_chosen_by_value_not_by_text(tmp_path: Path) -> None:
    root = _repo_with_commits(tmp_path, [("a.txt", "feat: a")])
    for tag in (f"{PREFIX}0.9.0", f"{PREFIX}0.10.0", f"{PREFIX}0.2.0"):
        _tag(root, tag)
    assert latest_release(subprocess_runner, root, PREFIX) == Release(
        PREFIX, (0, 10, 0)
    )


def test_tags_of_other_prefixes_and_other_forms_are_not_releases(
    tmp_path: Path,
) -> None:
    root = _repo_with_commits(tmp_path, [("a.txt", "feat: a")])
    for tag in (
        LATEST,
        "other--v9.9.9",
        f"{PREFIX}9.9.9-rc1",
        f"{PREFIX}latest",
        f"{PREFIX}1.2",
        "v9.9.9",
        "9.9.9",
    ):
        _tag(root, tag)
    assert latest_release(subprocess_runner, root, PREFIX) == Release(PREFIX, (0, 3, 0))


def test_each_prefix_is_its_own_series(tmp_path: Path) -> None:
    root = _repo_with_commits(tmp_path, [("a.txt", "feat: a")])
    for tag in ("one--v1.0.0", "one--v1.1.0", "two--v5.0.0", "two-x--v9.0.0"):
        _tag(root, tag)
    assert latest_release(subprocess_runner, root, "one--v") == Release(
        "one--v", (1, 1, 0)
    )
    assert latest_release(subprocess_runner, root, "two--v") == Release(
        "two--v", (5, 0, 0)
    )
    assert latest_release(subprocess_runner, root, "three--v") is None


def test_a_bare_v_prefix_ignores_a_tag_that_only_starts_with_v(tmp_path: Path) -> None:
    root = _repo_with_commits(tmp_path, [("a.txt", "feat: a")])
    for tag in ("v1.2.3", "vscode-9.9.9", "v2.0"):
        _tag(root, tag)
    assert latest_release(subprocess_runner, root, "v") == Release("v", (1, 2, 3))


def test_a_repository_without_a_tag_has_no_release(tmp_path: Path) -> None:
    root = _repo_with_commits(tmp_path, [("a.txt", "feat: a")])
    assert latest_release(subprocess_runner, root, PREFIX) is None


def test_latest_release_lists_only_the_tags_of_its_prefix() -> None:
    runner = FakeRunner(tags=[LATEST])
    assert latest_release(runner, Path("repo"), PREFIX) == Release(PREFIX, (0, 3, 0))
    assert runner.call("tag --list") == [
        "git",
        "-C",
        "repo",
        "tag",
        "--list",
        f"{PREFIX}*",
    ]


def test_an_unusable_prefix_is_refused_before_any_command_runs() -> None:
    refused = FakeRunner(tags=[])
    with pytest.raises(SemverError):
        latest_release(refused, Path("repo"), "a*")
    assert refused.calls == []


def test_a_failing_tag_listing_names_the_command_and_its_stderr() -> None:
    with pytest.raises(CommandError, match="exited 3: tag --list refused"):
        latest_release(FakeRunner(tags=[], fail="tag --list"), Path("repo"), PREFIX)


def test_a_missing_git_is_named_not_left_as_a_traceback() -> None:
    with pytest.raises(CommandError, match="git is not installed"):
        latest_release(FakeRunner(tags=[], missing="git"), Path("repo"), PREFIX)


# ---------------------------------------------------------------------------
# the commit subjects since a release: the command line, then real git
# ---------------------------------------------------------------------------


def test_the_subjects_are_read_since_the_release_tag() -> None:
    runner = FakeRunner(tags=[], subjects=["fix: a"])
    assert subjects_since(runner, Path("repo"), Release(PREFIX, (0, 3, 0))) == [
        "fix: a"
    ]
    assert runner.call("log --format=%s") == [
        "git",
        "-C",
        "repo",
        "log",
        "--format=%s",
        *PLAIN_LOG,
        f"refs/tags/{LATEST}..HEAD",
    ]


def test_before_a_release_every_commit_is_read() -> None:
    runner = FakeRunner(tags=[], subjects=["fix: a"])
    subjects_since(runner, Path("repo"), None)
    assert runner.call("log --format=%s")[-1] == "HEAD"


def test_the_path_filter_follows_a_separator_on_the_command_line() -> None:
    runner = FakeRunner(tags=[])
    path_filter = PathFilter(
        include=("profiles/demo/", "docs/"), exclude=(f"{EXCLUDE}docs/x/",)
    )
    subjects_since(runner, Path("repo"), Release(PREFIX, (0, 3, 0)), path_filter)
    assert runner.call("log --format=%s")[5 + len(PLAIN_LOG) :] == [
        f"refs/tags/{LATEST}..HEAD",
        "--",
        "profiles/demo/",
        "docs/",
        f"{EXCLUDE}docs/x/",
    ]


def test_the_default_filter_adds_no_pathspec_and_no_separator() -> None:
    assert NO_PATH_FILTER == PathFilter()
    assert NO_PATH_FILTER.pathspecs() == ()
    runner = FakeRunner(tags=[])
    subjects_since(runner, Path("repo"), Release(PREFIX, (0, 3, 0)))
    assert "--" not in runner.call("log --format=%s")


def test_a_failing_history_read_names_the_command_and_its_stderr() -> None:
    runner = FakeRunner(tags=[], fail="log --format=%s")
    with pytest.raises(CommandError, match="exited 3: log --format=%s refused"):
        subjects_since(runner, Path("repo"), None)


_HISTORY = [
    ("profiles/demo/a.txt", "feat: demo thing"),
    ("profiles/other/b.txt", "fix: other thing"),
    ("tools/c.txt", "docs: tools thing"),
]
_AFTER_THE_TAG = [
    ("profiles/demo/d.txt", "feat(demo): more demo"),
    ("src/e.txt", "fix: source"),
    ("profiles/other/f.txt", "feat: other feature"),
    ("docs/g.txt", "docs: a note"),
]


def _tagged_history(tmp_path: Path) -> tuple[Path, Release]:
    root = _repo_with_commits(tmp_path, _HISTORY)
    release = Release(PREFIX, (0, 1, 0))
    _tag(root, release.tag)
    for path, subject in _AFTER_THE_TAG:
        commit_text(root, path, f"{subject}\n", subject)
    return root, release


def test_without_a_filter_every_subject_since_the_tag_is_counted_newest_first(
    tmp_path: Path,
) -> None:
    root, release = _tagged_history(tmp_path)
    assert subjects_since(subprocess_runner, root, release) == [
        "docs: a note",
        "feat: other feature",
        "fix: source",
        "feat(demo): more demo",
    ]


def test_an_include_counts_only_the_commits_that_touch_it(tmp_path: Path) -> None:
    root, release = _tagged_history(tmp_path)
    path_filter = PathFilter(include=("profiles/demo/",))
    assert subjects_since(subprocess_runner, root, release, path_filter) == [
        "feat(demo): more demo"
    ]


def test_an_exclude_removes_the_commits_that_only_touch_it(tmp_path: Path) -> None:
    root, release = _tagged_history(tmp_path)
    path_filter = PathFilter(include=(".",), exclude=(f"{EXCLUDE}profiles/",))
    assert subjects_since(subprocess_runner, root, release, path_filter) == [
        "docs: a note",
        "fix: source",
    ]


def test_an_exclude_narrows_an_include_to_the_rest_of_its_tree(tmp_path: Path) -> None:
    root, release = _tagged_history(tmp_path)
    path_filter = PathFilter(
        include=("profiles/",), exclude=(f"{EXCLUDE}profiles/other/",)
    )
    assert subjects_since(subprocess_runner, root, release, path_filter) == [
        "feat(demo): more demo"
    ]


def test_several_includes_count_a_commit_touching_either(tmp_path: Path) -> None:
    root, release = _tagged_history(tmp_path)
    path_filter = PathFilter(include=("profiles/demo/", "src/"))
    assert subjects_since(subprocess_runner, root, release, path_filter) == [
        "fix: source",
        "feat(demo): more demo",
    ]


def test_before_a_release_the_filter_still_narrows_the_whole_history(
    tmp_path: Path,
) -> None:
    root, _ = _tagged_history(tmp_path)
    path_filter = PathFilter(include=("profiles/demo/",))
    assert subjects_since(subprocess_runner, root, None, path_filter) == [
        "feat(demo): more demo",
        "feat: demo thing",
    ]


@pytest.mark.parametrize("spec", _OTHER_EXCLUSION_SPELLINGS)
def test_git_reads_another_spelling_as_exclusion_so_the_filter_refuses_it_as_include(
    tmp_path: Path, spec: str
) -> None:
    """Why only `:(exclude)` is allowed: these spellings change the filter into the
    opposite.

    Handed to `git log` as the only pathspec, each one counts what the declared
    exclusion counts, every commit except those touching `profiles/`, and not the
    commits touching it, which is what an include named `profiles/` was meant to count.
    """
    root, release = _tagged_history(tmp_path)

    def subjects(*pathspecs: str) -> list[str]:
        done = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "log",
                "--format=%s",
                f"refs/tags/{release.tag}..HEAD",
                "--",
            ]
            + list(pathspecs),
            capture_output=True,
            text=True,
            check=True,
            timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
        )
        return done.stdout.splitlines()

    declared_exclusion = PathFilter(include=(".",), exclude=(f"{EXCLUDE}profiles/",))
    assert subjects(spec) == subjects(*declared_exclusion.pathspecs())
    assert subjects(spec) != subjects("profiles/")
    with pytest.raises(SemverError, match="pathspec magic"):
        PathFilter(include=(spec,))
    with pytest.raises(SemverError, match="exclusion pathspec"):
        PathFilter(include=(".",), exclude=(spec,))


def test_a_filter_that_matches_nothing_counts_nothing(tmp_path: Path) -> None:
    root, release = _tagged_history(tmp_path)
    path_filter = PathFilter(include=("no/such/path/",))
    assert subjects_since(subprocess_runner, root, release, path_filter) == []


@pytest.mark.parametrize("setting", OUTPUT_SETTINGS.values(), ids=OUTPUT_SETTINGS)
def test_signed_commit_subjects_are_read_as_written_whatever_git_is_set_to_print(
    tmp_path: Path, setting: tuple[str, str]
) -> None:
    """Only `log.showSignature` changes what the subject format prints: the verdict on
    each signed commit becomes a line of its own, and an extra line reads as a subject.
    Git applies `log.decorate` and `color.ui` to a built-in format and not to a subject,
    so their cases guard that, and the command line cases above pin the options that
    keep it so."""
    root, release = _tagged_history(tmp_path)
    key = signing_key(tmp_path / "keys")
    verify_with(root, key)
    signed = [("src/s.txt", "fix: signed one"), ("docs/s.txt", "feat: signed two")]
    for path, subject in signed:
        commit_signed(root, path, f"{subject}\n", subject, key)
    set_output_setting(root, setting)
    after_the_tag = [subject for _, subject in (*_AFTER_THE_TAG, *signed)]

    assert subjects_since(subprocess_runner, root, release) == after_the_tag[::-1]
    path_filter = PathFilter(include=("src/",))
    assert subjects_since(subprocess_runner, root, release, path_filter) == [
        "fix: signed one",
        "fix: source",
    ]
