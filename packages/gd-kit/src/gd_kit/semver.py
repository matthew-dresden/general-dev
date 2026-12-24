"""Versions, the newest release for a tag prefix, and the next version the merged titles
call for.

A release is a git tag `<prefix><major>.<minor>.<patch>`. The prefix is what makes one
repository able to hold several release series side by side: `demo--v1.2.0` and
`core--v3.0.1` are releases of different things, and each is found and bumped on its
own. Only a tag of exactly that shape and that prefix is a release of the series, so a
tag of another prefix, a pre-release, or a tag that merely starts the same way is
ignored, and the newest is chosen by value (0.10.0 is newer than 0.9.0), never by text.
`version_of` reads one tag against a prefix with that same rule, and `series_prefix`
finds the prefix of a release tag, so a caller that knows one release of a series can
tell whether another tag is a release of it.

A pull request merges by squash with its title as the commit's subject, so the subjects
on the default branch since the last release tag are the titles merged since then, and
`gd_kit.conventional` says what each one means for the version. `PathFilter` narrows
which commits count to those that touch some paths, so one repository can release a part
of itself from the commits that changed that part. It becomes the pathspecs after `--`
in `git log`; an exclusion needs an inclusion beside it, because git has no meaning for
an exclusion alone. A filter accepts plain includes and the one spelling
`:(exclude)<path>` of an exclusion, and refuses every other pathspec that starts with
`:`, so a spelling git reads as an exclusion cannot be passed off as an include.

`validate_name` is the grammar a release name must follow, `[a-z0-9]+(-[a-z0-9]+)*`, so
no name starts or ends with a hyphen or holds two in a row, with the words a caller
reserves refused so a name cannot collide with something the caller already uses.
`name_problem` is the same rule as a message, for a caller that collects every problem
in a file instead of stopping at the first.

Every git call goes through an injected `Runner`, so the decisions are driven with a
fake.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from gd_kit.conventional import Level, release_level
from gd_kit.gitcmd import PLAIN_LOG_OPTIONS
from gd_kit.runner import Runner, run_checked

Version = tuple[int, int, int]

INITIAL_VERSION: Version = (0, 1, 0)

_VERSION = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
# A release tag split at its version. The prefix is the shortest text that leaves a
# strict version, so `app-v10.0.0` has the prefix `app-v` and not `app-v1`.
_RELEASE = re.compile(f"(.+?){_VERSION.pattern}")

# A prefix is literal text git is asked to match with a trailing `*`, so it holds no
# glob character, no space and no leading hyphen that git would read as an option. It
# does not end in a digit or a dot either, because a version begins with a digit: a
# prefix that ended in one could claim part of another series' version (`app` and `app1`
# would both read the tag `app10.0.0`). The trailing lookbehind states that.
_PREFIX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*(?<![0-9.])")

NAME_GRAMMAR = "[a-z0-9]+(-[a-z0-9]+)*"
_NAME = re.compile(NAME_GRAMMAR)

# The one spelling of an exclusion a filter accepts: the long magic form over a path
# that does not start with whitespace. Git has other spellings (`:!x`, `:^x`,
# `:(top,exclude)x`), and a pathspec that starts with `:` is magic whatever follows, so
# the filter allows this form and refuses the rest, instead of keeping a list of the
# spellings to refuse.
_EXCLUSION = re.compile(r":\(exclude\)\S.*")
_EXCLUSION_FORM = ":(exclude)<path>"


class SemverError(ValueError):
    """Raised for a version, prefix, name or path filter that cannot be used as
    given."""


def parse_version(text: str) -> Version | None:
    """The three numbers of strict `major.minor.patch` text, or None for anything else.

    Strict means no leading zero, no pre-release, no build metadata, no `v`, and no
    whitespace.
    """
    match = _VERSION.fullmatch(text)
    return None if match is None else (int(match[1]), int(match[2]), int(match[3]))


def version_of(tag: str, prefix: str) -> Version | None:
    """The version of `tag` when it is a release tag of the series `prefix`, else None.

    The tag is the prefix and then a strict version and nothing more, so
    `<prefix>1.2.3-rc1`, `<prefix>1.2` and a tag that holds the prefix in the middle are
    not releases of the series.
    """
    return parse_version(tag.removeprefix(prefix)) if tag.startswith(prefix) else None


def series_prefix(tag: str) -> str:
    """The prefix of the release tag `tag`: the text before its `major.minor.patch`
    version.

    Raises:
        SemverError: the tag does not end in a strict version, or what comes before it
            is not a usable prefix.
    """
    match = _RELEASE.fullmatch(tag)
    if match is None:
        raise SemverError(
            f"ERROR: {tag!r} is not a release tag; it must be a prefix and then a "
            "version, major.minor.patch, with no leading zero in a number"
        )
    return validate_prefix(match[1])


def format_version(numbers: Version) -> str:
    """The `major.minor.patch` text of `numbers`."""
    return ".".join(map(str, numbers))


def bump(numbers: Version, level: Level) -> Version:
    """The version after `numbers` at `level`; the parts below the bumped one reset to
    zero."""
    major, minor, patch = numbers
    if level is Level.MAJOR:
        return (major + 1, 0, 0)
    if level is Level.MINOR:
        return (major, minor + 1, 0)
    return (major, minor, patch + 1)


def validate_prefix(prefix: str) -> str:
    """`prefix`, once it is known to be safe to hand to `git tag --list <prefix>*`.

    Raises:
        SemverError: the prefix is empty, holds a glob character, a space or a newline,
            starts with a hyphen, or ends in a digit or a dot.
    """
    if _PREFIX.fullmatch(prefix) is None:
        raise SemverError(
            f"ERROR: {prefix!r} is not a usable tag prefix; it must start with a "
            "letter or digit, hold only letters, digits and . _ / - so git reads it as "
            "literal text, and not end in a digit or a dot, because a version begins "
            "with a digit and a prefix that ended in one could claim part of another "
            "series' version"
        )
    return prefix


def name_problem(name: str, *, reserved: Collection[str]) -> str | None:
    """Why `name` cannot be used, or None when it follows `NAME_GRAMMAR` and is not
    reserved.

    The text names the name and the rule, and carries no prefix, so a caller that
    collects every problem in a file puts it after the place it found the name.
    """
    if _NAME.fullmatch(name) is None:
        return f"{name!r} is not a valid name; it must match {NAME_GRAMMAR}"
    if name in reserved:
        return (
            f"{name!r} is a reserved name; the reserved names are "
            f"{', '.join(sorted(reserved))}"
        )
    return None


def validate_name(name: str, *, reserved: Collection[str]) -> str:
    """`name`, once it is known to follow `NAME_GRAMMAR` and not to be a reserved word.

    Raises:
        SemverError: the name is outside the grammar, or equals one of the `reserved`
            words.
    """
    problem = name_problem(name, reserved=reserved)
    if problem is not None:
        raise SemverError(f"ERROR: {problem}")
    return name


@dataclass(frozen=True)
class Release:
    """One release of a series: the tag prefix and the version."""

    prefix: str
    numbers: Version

    def __post_init__(self) -> None:
        validate_prefix(self.prefix)

    @property
    def version(self) -> str:
        return format_version(self.numbers)

    @property
    def tag(self) -> str:
        return f"{self.prefix}{self.version}"


@dataclass(frozen=True)
class PathFilter:
    """Which paths a commit must touch to count: git pathspecs, includes then excludes.

    An include is a plain pathspec, and `.` means the whole tree; one that starts with
    `:` is pathspec magic and is refused. An exclude is exactly `:(exclude)<path>` over
    a non-blank path; the other spellings git reads as an exclusion are refused too, so
    there is one way to write it. An exclusion with no inclusion is refused, so the
    scope of a series is always written down and never implied.
    """

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for spec in (*self.include, *self.exclude):
            if not spec.strip():
                raise SemverError("ERROR: a path filter holds a blank pathspec")
        if self.exclude and not self.include:
            raise SemverError(
                "ERROR: a path filter with excludes needs at least one include; "
                "use '.' to include the whole tree"
            )
        for spec in self.exclude:
            if _EXCLUSION.fullmatch(spec) is None:
                raise SemverError(
                    f"ERROR: {spec!r} is not an exclusion pathspec; an exclude must be "
                    f"exactly {_EXCLUSION_FORM!r} over a non-blank path"
                )
        for spec in self.include:
            if spec.startswith(":"):
                raise SemverError(
                    f"ERROR: {spec!r} starts with ':', which git reads as pathspec "
                    "magic; an include is a plain path, and an exclusion is listed "
                    f"under exclude as {_EXCLUSION_FORM!r}"
                )

    def pathspecs(self) -> tuple[str, ...]:
        """The includes then the excludes, as `git log` takes them after `--`."""
        return (*self.include, *self.exclude)


# The default for a caller that wants every commit. A module-level value rather than a
# call in a signature, so no mutable default is built at definition time.
NO_PATH_FILTER = PathFilter()


def latest_release(runner: Runner, root: Path, prefix: str) -> Release | None:
    """The highest release already tagged with `prefix`, or None before the first.

    Raises:
        SemverError: `prefix` is not usable. Nothing has run by then.
        CommandError: git is missing or cannot list the tags.
    """
    validate_prefix(prefix)
    listed = run_checked(
        runner, ["git", "-C", str(root), "tag", "--list", f"{prefix}*"]
    )
    versions = [
        version for tag in listed.split() if (version := version_of(tag, prefix))
    ]
    return Release(prefix, max(versions)) if versions else None


def subjects_since(
    runner: Runner,
    root: Path,
    latest: Release | None,
    path_filter: PathFilter = NO_PATH_FILTER,
) -> list[str]:
    """The subject of every commit on HEAD after `latest` that `path_filter` admits.

    Before a release exists, every commit counts. With no filter the command line
    carries no `--`, so it is the plain history walk. `PLAIN_LOG_OPTIONS` are on the
    command line, so a person's `log.showSignature` does not put the verdict on a signed
    commit ahead of its subject, where it would be read as a subject of its own.

    Raises:
        CommandError: git is missing or cannot read the history.
    """
    revisions = "HEAD" if latest is None else f"refs/tags/{latest.tag}..HEAD"
    command = [
        "git",
        "-C",
        str(root),
        "log",
        "--format=%s",
        *PLAIN_LOG_OPTIONS,
        revisions,
    ]
    specs = path_filter.pathspecs()
    if specs:
        command += ["--", *specs]
    return run_checked(runner, command).splitlines()


def next_release(
    prefix: str, latest: Release | None, subjects: Sequence[str]
) -> Release | None:
    """The release the subjects since `latest` call for, or None when none of them is a
    release."""
    level = release_level(subjects)
    if level is None:
        return None
    if latest is None:
        return Release(prefix, INITIAL_VERSION)
    return Release(prefix, bump(latest.numbers, level))
