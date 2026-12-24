"""The GitHub repository settings and rulesets a JSON file declares, verified and
applied.

Whether a pull request may merge on its own, by which method, and behind which checks is
GitHub configuration, and configuration nobody wrote down drifts. A JSON file, such as
`config/github-settings.json`, declares it in one place:

- `repository`: the merge methods, the squash commit title and message, auto-merge, and
  deletion of the branch after a merge, each a key of the `PATCH repos/{owner}/{repo}`
  call;
- `rulesets`: a list of rulesets, each in the shape of the rulesets API, with its rules.
  Each has a `name`, unique in the list and with no white space at either end, and a
  `target`, `branch` or `tag`. Exactly one targets `branch`: it protects the default
  branch and requires the status checks, and it is the one the auto-merge gate reads.
  Any number target `tag`, such as one that stops a release tag from being moved or
  deleted. Each also declares its `enforcement`, `conditions.ref_name.include` as a
  non-empty list of strings, `conditions.ref_name.exclude` as a list of strings and
  `bypass_actors` as a list. Nothing left out is read as a default, because `verify`
  compares only what is declared, so an entry that left one out would agree with
  whatever GitHub holds, and `apply` would send a body GitHub may refuse after earlier
  writes were made.

`verify` reads the live settings through `gh api` and reports every difference of the
repository and of every declared ruleset, each line naming its ruleset, so one run shows
all the drift and not only the first. A declared ruleset that does not exist live is one
difference; a live ruleset the declaration does not name is not a difference, because
only what is declared is compared. `apply` writes the declaration and judges each write
by the response GitHub gives to it. `gh api` prints that response, the repository or
the ruleset as it now stands, and `apply` compares it with the declaration the way
`verify` compares a read, and fails if it differs. It does not read the settings again
after a write: a read right after a write has been seen to return the old state though
the write had landed, and a `verify` moments later matched. What `apply` did not write
already matched when it read first, and what it wrote is compared with the response to
that write, so a later read would add only that risk. A response that is empty, is not
JSON or is not an object is an error that names the write, and a read never stands in
for it. Order matters when it writes: auto-merge merges a pull request the moment its
required checks pass, so with auto-merge on, the rulesets are written first, in the
order the file lists them, the response to each checked, and only then is auto-merge
enabled; with auto-merge off, auto-merge is disabled first and the rulesets are changed
after it. Only what differs is written, and when nothing differs `apply` says so. After
a write it ends by saying that the responses matched, and that `make github-verify`
reads the live settings.

Before it writes anything `apply` saves the live state as JSON at a path the caller
gives: the live value of every repository key the declaration names, and the live state
of every declared ruleset under its name (null when it does not exist yet), so what it
changes can be restored. A path that already exists is refused, never overwritten,
because the earlier backup may be the only copy of a state worth restoring. The path
comes from `--backup <path>` or from `--backup-env NAME`, the name of an environment
variable that holds it, and exactly one is required. `make github-apply` passes the
second, so the path is never written into shell text, and a path that holds shell
syntax, such as a quote or a semicolon, is one path and runs nothing. A path that holds
a function call, such as `$(shell ...)`, is evaluated by `make` when it is given as an
argument, so give such a path in the environment. A variable that is not set or is
empty is refused, naming it, with exit status 2, before anything is sent to GitHub or
written. `apply` reports
each step the moment it completes, and when a step fails it says which writes
were already made, which write it had sent when it failed, whose outcome is unknown, and
where the backup is, because a failure half way leaves GitHub in a state somebody has to
understand. A response that differs from the declaration is reported with every
difference, in the lines `verify` prints, and, like a write whose outcome is unknown,
ends with the instruction to run `make github-verify`, which shows what GitHub holds
now.

A declaration that turns auto-merge on is refused unless its branch ruleset would gate
it: enforcement `active`, `~DEFAULT_BRANCH` among the refs it includes and no ref
excluded at all, and a required status checks rule with at least one check. GitHub
applies an exclude over an include, and a declaration cannot know the default branch's
name, so a literal name or a glob in `exclude` could leave it ungated. Without those,
auto-merge would merge a pull request that nothing checked. No other ruleset is read for
this: a tag ruleset gates no merge.

Only rulesets the repository itself holds are considered. An organization ruleset of the
same name is another object and is never read as, or written in place of, a declared
one. The listing is one page, and a full page is refused: a declared ruleset could be on
the next one, and guessing that it does not exist would create a duplicate.

Comparison is by what the declaration names. A key the API adds, such as an id or a
link, is not a difference. A collection keyed by a name, the rules by type and the
required checks by context, is compared by key and ignores order, and a key live and not
declared is a difference there, because an extra rule or an extra required check changes
what can merge. A list of plain strings is compared as a set of values.

The `gh` runner is injected, so every case is driven with a fake and nothing here
touches the network. The repository comes from `--repo`, else `GITHUB_REPOSITORY`, else
gh resolves it from the checkout it runs in.

    python3 -m gd_kit.github_settings verify --config config/github-settings.json
    python3 -m gd_kit.github_settings apply --config config/github-settings.json \
        --backup <path>
    python3 -m gd_kit.github_settings apply --config config/github-settings.json \
        --backup-env <NAME>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from gd_kit.nesting import TooDeepError, parse_json
from gd_kit.runner import (
    REPOSITORY_ENV_VAR,
    CommandError,
    Runner,
    run_checked,
    subprocess_runner,
)

# The keys of the `repository` object, and the type each holds. Every key is required,
# so the file states every merge decision and none is left to a default.
_BOOLEAN_KEYS = (
    "allow_squash_merge",
    "allow_merge_commit",
    "allow_rebase_merge",
    "allow_auto_merge",
    "delete_branch_on_merge",
)
_STRING_KEYS = ("squash_merge_commit_title", "squash_merge_commit_message")
_REPOSITORY_KEYS = frozenset((*_BOOLEAN_KEYS, *_STRING_KEYS))

_TOP_LEVEL_KEYS = frozenset(("repository", "rulesets"))

_STATUS_CHECKS_RULE = "required_status_checks"

# The verbs a failed write is reported with: what was sent, in the words of the report.
_CREATE = "create"
_UPDATE = "update"

# What a ruleset may target. A branch ruleset is the one that gates a merge, and there
# is exactly one of them; a tag ruleset protects tags, and there may be any number.
_BRANCH_TARGET = "branch"
_TAG_TARGET = "tag"
_TARGETS = (_BRANCH_TARGET, _TAG_TARGET)

# What a ruleset may be enforced as: `active` holds back what it forbids, `evaluate`
# only records it, and `disabled` does nothing. Every ruleset declares one of them.
_ENFORCEMENT_ACTIVE = "active"
_ENFORCEMENTS = (_ENFORCEMENT_ACTIVE, "evaluate", "disabled")

# What the branch ruleset must say for auto-merge to be safe behind it: it is enforced,
# and it covers the default branch of the repository, whatever that branch is called.
_DEFAULT_BRANCH_REF = "~DEFAULT_BRANCH"

# The page size asked of the rulesets listing. The listing is not paged through: a full
# page is refused, because a ruleset being looked for might be on the next one.
_RULESETS_PER_PAGE = 100

# The one source of ruleset that is the repository's own, as the listing reports it.
_REPOSITORY_SOURCE = "Repository"


class GitHubSettingsError(RuntimeError):
    """The declaration or an answer from GitHub cannot be used; the message names the
    cause."""


@dataclass(frozen=True)
class Settings:
    """What the file declares: the repository settings, and the rulesets in the order
    listed."""

    repository: dict[str, Any]
    rulesets: tuple[dict[str, Any], ...]

    @property
    def branch_ruleset(self) -> dict[str, Any]:
        """The one ruleset that targets a branch, the one the auto-merge gate reads."""
        (branch,) = [
            ruleset for ruleset in self.rulesets if ruleset["target"] == _BRANCH_TARGET
        ]
        return branch

    @property
    def ruleset_names(self) -> tuple[str, ...]:
        return tuple(str(ruleset["name"]) for ruleset in self.rulesets)


@dataclass(frozen=True)
class LiveRuleset:
    """A declared ruleset as GitHub holds it: the id that addresses it, and its
    state."""

    ruleset_id: int
    ruleset: dict[str, Any]


@dataclass(frozen=True)
class Live:
    """What GitHub answered: the repository, and each declared ruleset by name.

    A ruleset that does not exist live is None under its name.
    """

    repository: dict[str, Any]
    rulesets: dict[str, LiveRuleset | None]


# ---------------------------------------------------------------------------
# the declaration
# ---------------------------------------------------------------------------


def _keys_error(
    path: Path, where: str, expected: frozenset[str], actual: set[str]
) -> str:
    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    return (
        f"ERROR: {path} {where} must declare exactly {', '.join(sorted(expected))}; "
        f"missing: {', '.join(missing) or 'none'}; unexpected: "
        f"{', '.join(unexpected) or 'none'}"
    )


def _validate_repository(path: Path, repository: Any) -> None:
    if not isinstance(repository, dict):
        raise GitHubSettingsError(f"ERROR: {path} 'repository' must be an object")
    if set(repository) != _REPOSITORY_KEYS:
        raise GitHubSettingsError(
            _keys_error(path, "'repository'", _REPOSITORY_KEYS, set(repository))
        )
    for key in _BOOLEAN_KEYS:
        if not isinstance(repository[key], bool):
            raise GitHubSettingsError(
                f"ERROR: {path} repository.{key} must be a boolean, not "
                f"{repository[key]!r}"
            )
    for key in _STRING_KEYS:
        if not isinstance(repository[key], str):
            raise GitHubSettingsError(
                f"ERROR: {path} repository.{key} must be a string, not "
                f"{repository[key]!r}"
            )


def _validate_required_checks(path: Path, where: str, checks: Any) -> None:
    if not isinstance(checks, list):
        raise GitHubSettingsError(
            f"ERROR: {path} {where} "
            "required_status_checks.parameters.required_status_checks must be a list"
        )
    seen: set[str] = set()
    for index, check in enumerate(checks):
        if not isinstance(check, dict) or not isinstance(check.get("context"), str):
            raise GitHubSettingsError(
                f"ERROR: {path} {where} required check {index} must be an object with "
                "a string 'context'"
            )
        context = check["context"]
        integration_id = check.get("integration_id")
        if not isinstance(integration_id, int) or isinstance(integration_id, bool):
            raise GitHubSettingsError(
                f"ERROR: {path} {where} required check {context!r} needs an "
                f"'integration_id' that is an integer, not {integration_id!r}; it "
                "binds the check to the app that reports it"
            )
        if context in seen:
            raise GitHubSettingsError(
                f"ERROR: {path} {where} requires a check more than once: {context!r}"
            )
        seen.add(context)


def _label(index: int, ruleset: Any) -> str:
    """How an error names the entry at `index`: its place in the list, and its name if
    any."""
    name = ruleset.get("name") if isinstance(ruleset, dict) else None
    named = f" ({name!r})" if isinstance(name, str) and name.strip() else ""
    return f"rulesets[{index}]{named}"


def _is_list_of_strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _validate_enforcement(path: Path, where: str, ruleset: Mapping[str, Any]) -> None:
    choices = ", ".join(_ENFORCEMENTS)
    if "enforcement" not in ruleset:
        raise GitHubSettingsError(
            f"ERROR: {path} {where} has no 'enforcement'; it must be one of {choices}"
        )
    if ruleset["enforcement"] not in _ENFORCEMENTS:
        raise GitHubSettingsError(
            f"ERROR: {path} {where} has the enforcement {ruleset['enforcement']!r}; "
            f"it must be one of {choices}"
        )


def _validate_conditions(path: Path, where: str, ruleset: Mapping[str, Any]) -> None:
    """Refuse a ruleset that does not say which refs it covers, and which it leaves
    out."""
    conditions = ruleset.get("conditions")
    ref_name = conditions.get("ref_name") if isinstance(conditions, dict) else None
    if not isinstance(ref_name, dict):
        raise GitHubSettingsError(
            f"ERROR: {path} {where} 'conditions.ref_name' must be an object"
        )
    include = ref_name.get("include")
    if not _is_list_of_strings(include) or not include:
        raise GitHubSettingsError(
            f"ERROR: {path} {where} 'conditions.ref_name.include' must be a non-empty "
            "list of strings"
        )
    if not _is_list_of_strings(ref_name.get("exclude")):
        raise GitHubSettingsError(
            f"ERROR: {path} {where} 'conditions.ref_name.exclude' must be a list of "
            "strings"
        )


def _validate_rules(path: Path, where: str, rules: Any) -> None:
    if not isinstance(rules, list):
        raise GitHubSettingsError(
            f"ERROR: {path} {where} 'rules' must be a list of rules"
        )
    seen: set[str] = set()
    for position, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise GitHubSettingsError(
                f"ERROR: {path} {where} rule {position} must be an object"
            )
        rule_type = rule.get("type")
        if not isinstance(rule_type, str):
            raise GitHubSettingsError(
                f"ERROR: {path} {where} rule {position} must have a string 'type'"
            )
        if rule_type in seen:
            raise GitHubSettingsError(
                f"ERROR: {path} {where} declares more than one rule of type "
                f"{rule_type!r}"
            )
        seen.add(rule_type)
        parameters = rule.get("parameters")
        if rule_type == _STATUS_CHECKS_RULE and isinstance(parameters, dict):
            _validate_required_checks(
                path, where, parameters.get("required_status_checks", [])
            )


def _validate_ruleset(path: Path, index: int, ruleset: Any) -> None:
    """Refuse an entry that does not declare everything `apply` would send, and `verify`
    compare.

    A key left out is not read as a default: `verify` compares what is declared and so
    would agree with whatever GitHub holds, and `apply` would send a body GitHub may
    refuse after earlier writes were made.
    """
    where = _label(index, ruleset)
    if not isinstance(ruleset, dict):
        raise GitHubSettingsError(f"ERROR: {path} {where} must be an object")
    name = ruleset.get("name")
    if not isinstance(name, str) or not name.strip():
        raise GitHubSettingsError(f"ERROR: {path} {where} must have a non-blank 'name'")
    if name != name.strip():
        raise GitHubSettingsError(
            f"ERROR: {path} {where} has a 'name' with leading or trailing white space; "
            "the name is how the live ruleset is found, so remove the white space"
        )
    targets = ", ".join(_TARGETS)
    if "target" not in ruleset:
        raise GitHubSettingsError(
            f"ERROR: {path} {where} has no 'target'; it must be one of {targets}"
        )
    if ruleset["target"] not in _TARGETS:
        raise GitHubSettingsError(
            f"ERROR: {path} {where} has the target {ruleset['target']!r}; "
            f"it must be one of {targets}"
        )
    _validate_enforcement(path, where, ruleset)
    _validate_conditions(path, where, ruleset)
    if not isinstance(ruleset.get("bypass_actors"), list):
        raise GitHubSettingsError(
            f"ERROR: {path} {where} 'bypass_actors' must be a list"
        )
    _validate_rules(path, where, ruleset.get("rules"))


def _validate_rulesets(path: Path, rulesets: Any) -> None:
    """Refuse a list of rulesets that is invalid, or does not hold exactly one branch
    entry."""
    if not isinstance(rulesets, list):
        raise GitHubSettingsError(
            f"ERROR: {path} 'rulesets' must be a list of rulesets"
        )
    index_of_name: dict[str, int] = {}
    first_branch: int | None = None
    for index, ruleset in enumerate(rulesets):
        _validate_ruleset(path, index, ruleset)
        where = _label(index, ruleset)
        name = ruleset["name"]
        if name in index_of_name:
            earlier = f"rulesets[{index_of_name[name]}]"
            raise GitHubSettingsError(
                f"ERROR: {path} {where} repeats the name {name!r} of {earlier}; "
                "every name must be unique"
            )
        index_of_name[name] = index
        if ruleset["target"] != _BRANCH_TARGET:
            continue
        if first_branch is not None:
            raise GitHubSettingsError(
                f"ERROR: {path} {where} targets {_BRANCH_TARGET!r}, and so does "
                f"{_label(first_branch, rulesets[first_branch])}; exactly one ruleset "
                f"may target {_BRANCH_TARGET!r}, the one the auto-merge gate reads"
            )
        first_branch = index
    if first_branch is None:
        raise GitHubSettingsError(
            f"ERROR: {path} declares no ruleset that targets {_BRANCH_TARGET!r}; "
            "exactly one is required, because the auto-merge gate reads that one"
        )


def _validate_gates_auto_merge(path: Path, ruleset: Mapping[str, Any]) -> None:
    """Refuse a branch ruleset that would not hold back a pull request until its checks
    pass.

    `ruleset` has already been through `_validate_ruleset`, so it declares its
    enforcement and the `include` and `exclude` of its refs; a key left out was refused
    there, and is not read here as an empty list.
    """
    prefix = (
        f"ERROR: {path} turns repository.allow_auto_merge on, but the ruleset "
        f"{ruleset['name']!r}"
    )
    if ruleset["enforcement"] != _ENFORCEMENT_ACTIVE:
        raise GitHubSettingsError(
            f"{prefix} has enforcement {ruleset['enforcement']!r}, not "
            f"{_ENFORCEMENT_ACTIVE!r}, so it would not stop a pull request from merging"
        )
    ref_name = ruleset["conditions"]["ref_name"]
    if _DEFAULT_BRANCH_REF not in ref_name["include"]:
        raise GitHubSettingsError(
            f"{prefix} does not include {_DEFAULT_BRANCH_REF} in "
            "conditions.ref_name.include, so it would not gate merges into the default "
            "branch"
        )
    if ref_name["exclude"]:
        raise GitHubSettingsError(
            f"{prefix} has a conditions.ref_name.exclude that is not an empty list, "
            "and GitHub applies an exclude over an include, so the ruleset could leave "
            "the default branch ungated; a declaration cannot know the default "
            "branch's name, so it must exclude nothing"
        )
    for rule in ruleset["rules"]:
        if rule["type"] != _STATUS_CHECKS_RULE:
            continue
        parameters = rule.get("parameters")
        checks = (
            parameters.get(_STATUS_CHECKS_RULE)
            if isinstance(parameters, dict)
            else None
        )
        if not isinstance(checks, list) or not checks:
            raise GitHubSettingsError(
                f"{prefix} has a {_STATUS_CHECKS_RULE} rule that requires no check; "
                "it must require at least one"
            )
        return
    raise GitHubSettingsError(
        f"{prefix} has no {_STATUS_CHECKS_RULE} rule, so nothing would hold a "
        "pull request back until its checks pass"
    )


def _parse_json(text: str, name: str) -> Any:
    """The JSON in `text`, which `name` stands for in an error, and no deeper than the
    kit walks.

    Whatever is parsed here is later copied, compared, dumped or shown by code that
    recurses, so a document nested past `gd_kit.nesting.MAX_NESTING_DEPTH` is refused
    now, whether the parser read it or gave up on it first, and its content is never put
    in the message.

    Raises:
        GitHubSettingsError: `text` is not JSON, or is nested too deeply.
    """
    try:
        return parse_json(text, name)
    except json.JSONDecodeError as exc:
        raise GitHubSettingsError(f"ERROR: {name} is not valid JSON ({exc})") from exc
    except TooDeepError as exc:
        raise GitHubSettingsError(f"ERROR: {exc}") from exc


def load_settings(path: Path) -> Settings:
    """The declaration at `path`, once it is known to hold exactly what `apply` can
    write.

    Raises:
        GitHubSettingsError: the file cannot be read, is not JSON, is nested too deeply
            (`gd_kit.nesting.MAX_NESTING_DEPTH`), or does not have the shape above, or
            it turns auto-merge on behind a branch ruleset that would not gate it; the
            message names the first thing wrong.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GitHubSettingsError(f"ERROR: cannot read {path} ({exc})") from exc
    parsed = _parse_json(text, str(path))
    if not isinstance(parsed, dict) or set(parsed) != _TOP_LEVEL_KEYS:
        raise GitHubSettingsError(
            _keys_error(
                path,
                "the file",
                _TOP_LEVEL_KEYS,
                set(parsed) if isinstance(parsed, dict) else set(),
            )
        )
    _validate_repository(path, parsed["repository"])
    _validate_rulesets(path, parsed["rulesets"])
    settings = Settings(
        repository=parsed["repository"], rulesets=tuple(parsed["rulesets"])
    )
    if settings.repository["allow_auto_merge"]:
        _validate_gates_auto_merge(path, settings.branch_ruleset)
    return settings


# ---------------------------------------------------------------------------
# the live settings
# ---------------------------------------------------------------------------


def _base(repository: str | None) -> str:
    """The API path of the repository: named, or the placeholders gh fills from its
    checkout."""
    return f"repos/{repository}" if repository else "repos/{owner}/{repo}"


def _decode(text: str, source: str, expected: type) -> Any:
    """The JSON that `source`, a `gh api` call, printed, which must be of the `expected`
    kind.

    The one reading of an answer of GitHub, whether the call read or wrote, so a write's
    response is held to what a read's answer is.
    """
    answer = _parse_json(text, f"the answer of {source}")
    if not isinstance(answer, expected):
        kind = "object" if expected is dict else "list"
        raise GitHubSettingsError(
            f"ERROR: {source} answered {answer!r}; expected a JSON {kind}"
        )
    return answer


def _json(runner: Runner, path: str, expected: type) -> Any:
    """The JSON answer of `gh api <path>`, which must be of the `expected` kind."""
    text = run_checked(runner, ["gh", "api", path])
    return _decode(text, f"gh api {path}", expected)


def _ruleset_id(
    listing_path: str, ruleset_name: str, listing: Sequence[Any]
) -> int | None:
    """The id of the repository's own ruleset named `ruleset_name`, or None when it has
    none.

    A ruleset from another source, such as the organization, is skipped. Anything the
    choice depends on that the answer does not carry is refused, naming the field,
    rather than assumed.
    """
    matches: list[int] = []
    for entry in listing:
        if not isinstance(entry, dict):
            raise GitHubSettingsError(
                f"ERROR: gh api {listing_path} listed {entry!r}, which is not an object"
            )
        if entry.get("name") != ruleset_name:
            continue
        source_type = entry.get("source_type")
        if not isinstance(source_type, str):
            raise GitHubSettingsError(
                f"ERROR: gh api {listing_path} lists the ruleset {ruleset_name!r} "
                f"without a string 'source_type' (got {source_type!r}), so it cannot "
                "tell whether the repository owns it"
            )
        if source_type != _REPOSITORY_SOURCE:
            continue
        identifier = entry.get("id")
        if not isinstance(identifier, int) or isinstance(identifier, bool):
            raise GitHubSettingsError(
                f"ERROR: gh api {listing_path} lists the ruleset {ruleset_name!r} "
                f"without an 'id' that is an integer (got {identifier!r})"
            )
        matches.append(identifier)
    if len(matches) > 1:
        raise GitHubSettingsError(
            f"ERROR: more than one ruleset named {ruleset_name!r} exists; remove the "
            "extras so the name identifies one"
        )
    return matches[0] if matches else None


def _validate_live_ruleset(source: str, ruleset: Mapping[str, Any]) -> None:
    """Refuse a ruleset GitHub answered that the comparison cannot read, naming the
    field that is wrong.

    `source` is the `gh api` call that printed `ruleset`: a read of it, or the write of
    it whose response is compared.
    """
    if "rules" not in ruleset:
        return
    rules = ruleset["rules"]
    if not isinstance(rules, list):
        raise GitHubSettingsError(
            f"ERROR: {source} answered a ruleset whose 'rules' is not a list"
        )
    for index, rule in enumerate(rules):
        where = f"rules[{index}]"
        if not isinstance(rule, dict):
            raise GitHubSettingsError(
                f"ERROR: {source} answered a ruleset whose {where} is not an object"
            )
        if not isinstance(rule.get("type"), str):
            raise GitHubSettingsError(
                f"ERROR: {source} answered a ruleset whose {where} has no string 'type'"
            )
        parameters = rule.get("parameters")
        checks = (
            parameters.get(_STATUS_CHECKS_RULE)
            if isinstance(parameters, dict)
            else None
        )
        if not isinstance(checks, list):
            continue
        for position, check in enumerate(checks):
            if not isinstance(check, dict):
                raise GitHubSettingsError(
                    f"ERROR: {source} answered a ruleset whose {where} check "
                    f"{position} is not an object"
                )
            if not isinstance(check.get("context"), str):
                raise GitHubSettingsError(
                    f"ERROR: {source} answered a ruleset whose {where} check "
                    f"{position} has no string 'context'"
                )


def _read_ruleset(
    runner: Runner, base: str, listing_path: str, listing: Sequence[Any], name: str
) -> LiveRuleset | None:
    """The live ruleset the repository holds under `name`, or None when it holds
    none."""
    identifier = _ruleset_id(listing_path, name, listing)
    if identifier is None:
        return None
    path = f"{base}/rulesets/{identifier}"
    ruleset = _json(runner, path, dict)
    _validate_live_ruleset(f"gh api {path}", ruleset)
    return LiveRuleset(ruleset_id=identifier, ruleset=ruleset)


def read_live(
    runner: Runner, repository: str | None, ruleset_names: Sequence[str]
) -> Live:
    """The live repository and the rulesets named `ruleset_names`, read-only `gh api`
    calls.

    Only a ruleset the repository itself holds counts. The listing must fit in one page.

    Raises:
        GitHubSettingsError: an answer is not the JSON it should be or lacks a field the
            choice of ruleset or the comparison needs, the listing page is full, or two
            of the repository's rulesets share a name asked for.
        CommandError: gh is missing or a call fails.
    """
    base = _base(repository)
    repository_answer = _json(runner, base, dict)
    listing_path = (
        f"{base}/rulesets?includes_parents=false&per_page={_RULESETS_PER_PAGE}"
    )
    listing = _json(runner, listing_path, list)
    if len(listing) >= _RULESETS_PER_PAGE:
        raise GitHubSettingsError(
            f"ERROR: gh api {listing_path} answered a full page, so the listing is "
            f"full at {_RULESETS_PER_PAGE} entries and a declared ruleset "
            f"({', '.join(repr(name) for name in ruleset_names)}) may be beyond it; "
            "remove rulesets that are no longer used so the listing fits in one page"
        )
    return Live(
        repository=repository_answer,
        rulesets={
            name: _read_ruleset(runner, base, listing_path, listing, name)
            for name in ruleset_names
        },
    )


# ---------------------------------------------------------------------------
# comparison
# ---------------------------------------------------------------------------


class _Keyed(dict[str, Any]):
    """A collection compared by key, order ignored, where a key only live is also a
    difference."""


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _canonical_rules(rules: Sequence[Mapping[str, Any]]) -> _Keyed:
    """The rules keyed by type, each holding everything but the type, required checks by
    context."""
    keyed = _Keyed()
    for rule in rules:
        body = {key: value for key, value in rule.items() if key != "type"}
        parameters = body.get("parameters")
        if isinstance(parameters, dict) and isinstance(
            parameters.get(_STATUS_CHECKS_RULE), list
        ):
            checks = _Keyed(
                {check["context"]: check for check in parameters[_STATUS_CHECKS_RULE]}
            )
            body["parameters"] = {**parameters, _STATUS_CHECKS_RULE: checks}
        keyed[rule["type"]] = body
    return keyed


def _canonical_ruleset(ruleset: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: _canonical_rules(value) if key == "rules" else value
        for key, value in ruleset.items()
    }


def _compare(path: str, declared: Any, live: Any) -> list[str]:
    """Every way `live` fails to match `declared` at or below `path`."""
    if isinstance(declared, dict):
        if not isinstance(live, dict):
            return [f"{path}: live {_dump(live)}, declared {_dump(declared)}"]
        found: list[str] = []
        for key, wanted in declared.items():
            if key not in live:
                found.append(f"{path}.{key}: missing live, declared {_dump(wanted)}")
            else:
                found.extend(_compare(f"{path}.{key}", wanted, live[key]))
        if isinstance(declared, _Keyed):
            found.extend(
                f"{path}.{key}: not declared, live {_dump(value)}"
                for key, value in live.items()
                if key not in declared
            )
        return found
    if (
        isinstance(declared, list)
        and isinstance(live, list)
        and _all_strings(declared, live)
    ):
        declared, live = sorted(declared), sorted(live)
    if declared != live:
        return [f"{path}: live {_dump(live)}, declared {_dump(declared)}"]
    return []


def _all_strings(*lists: Sequence[Any]) -> bool:
    return all(isinstance(item, str) for items in lists for item in items)


def _repository_differences(
    declared: Mapping[str, Any], live: Mapping[str, Any]
) -> list[str]:
    """Every difference between the declared repository settings and a repository as
    GitHub answered it, which is a read of it or the response to a write of it."""
    return _compare("repository", declared, live)


def _ruleset_differences(
    declared: Mapping[str, Any], live: Mapping[str, Any] | None
) -> list[str]:
    """Every difference between one declared ruleset and a ruleset as GitHub answered
    it, each naming the ruleset; None is a ruleset that does not exist.

    `live` is a read of the ruleset or the response to a write of it, so a read and a
    response are compared in the one way.
    """
    path = f"ruleset {declared['name']}"
    if live is None:
        return [f"{path}: does not exist"]
    return _compare(path, _canonical_ruleset(declared), _canonical_ruleset(live))


def _state_of(found: LiveRuleset | None) -> Mapping[str, Any] | None:
    """The state of a ruleset as read, None when it does not exist."""
    return None if found is None else found.ruleset


def _rulesets_differences(settings: Settings, live: Live) -> list[str]:
    return [
        line
        for declared in settings.rulesets
        for line in _ruleset_differences(
            declared, _state_of(live.rulesets[declared["name"]])
        )
    ]


def differences(settings: Settings, live: Live) -> list[str]:
    """Every difference between the declaration and the live settings; empty when they
    match.

    The repository settings come first, then each ruleset in the order the file lists
    them. Pure: it reads nothing but its two arguments.
    """
    return [
        *_repository_differences(settings.repository, live.repository),
        *_rulesets_differences(settings, live),
    ]


def verify(settings: Settings, runner: Runner, repository: str | None) -> list[str]:
    """Read the live settings and return every difference from the declaration.

    Raises:
        GitHubSettingsError: an answer from GitHub is not the JSON it should be.
        CommandError: gh is missing or a call fails.
    """
    return differences(settings, read_live(runner, repository, settings.ruleset_names))


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def _write_backup(backup: Path, settings: Settings, live: Live) -> None:
    """Save what `apply` is about to change: the live value of each declared repository
    key, and the live state of each declared ruleset (null when it does not exist). A
    path that exists is refused, never overwritten."""
    saved = {
        "repository": {
            key: live.repository[key]
            for key in settings.repository
            if key in live.repository
        },
        "rulesets": {
            name: None if found is None else found.ruleset
            for name, found in live.rulesets.items()
        },
    }
    try:
        backup.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise _cannot_write_backup(backup, exc) from exc
    try:
        with backup.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(saved, indent=2, sort_keys=True) + "\n")
    except FileExistsError as exc:
        raise GitHubSettingsError(
            f"ERROR: the backup {backup} already exists and was not overwritten; "
            "choose a path that does not exist, or move the earlier backup away; "
            "nothing was changed"
        ) from exc
    except OSError as exc:
        raise _cannot_write_backup(backup, exc) from exc


def _cannot_write_backup(backup: Path, exc: OSError) -> GitHubSettingsError:
    return GitHubSettingsError(
        f"ERROR: cannot write the backup {backup} ({exc}); nothing was changed"
    )


def _rulesets_phrase(names: Sequence[str]) -> str:
    return f"{'ruleset' if len(names) == 1 else 'rulesets'} {', '.join(names)}"


def _backed_up(backup: Path, live: Live) -> str:
    """The report of the backup: what it holds, and the declared rulesets that do not
    exist yet."""
    held = [name for name, found in live.rulesets.items() if found is not None]
    absent = [name for name, found in live.rulesets.items() if found is None]
    message = f"backed up the live repository settings to {backup}"
    if held:
        message = (
            f"backed up the live repository settings and {_rulesets_phrase(held)} to "
            f"{backup}"
        )
    if absent:
        verb = "exists" if len(absent) == 1 else "exist"
        message += f" (no {_rulesets_phrase(absent)} {verb} yet)"
    return message


@dataclass(frozen=True)
class _Write:
    """One write `apply` sends: what it is called in a report, and the call that sends
    it."""

    attempt: str
    method: str
    path: str
    body: Mapping[str, Any]

    @property
    def source(self) -> str:
        """How an error names the call: the command, and the write it was sent for."""
        return f"gh api --method {self.method} {self.path} (to {self.attempt})"


def _send(runner: Runner, write: _Write) -> dict[str, Any]:
    """Send `write` and return what GitHub answered it with: the repository or the
    ruleset as it now stands, a JSON object.

    GitHub answers a write with what it wrote, so the answer is what `apply` compares
    with the declaration, and a read made after the write is never needed. An answer
    that is empty or is not a JSON object is refused, naming the write, and is never
    made up for by a read.

    Raises:
        GitHubSettingsError: the answer is empty, is not JSON, is nested too deeply, or
            is not an object.
        CommandError: gh is missing or the call fails.
    """
    text = run_checked(
        runner,
        ["gh", "api", "--method", write.method, write.path, "--input", "-"],
        json.dumps(write.body),
    )
    if not text.strip():
        raise GitHubSettingsError(
            f"ERROR: {write.source} answered no body, so what it wrote cannot be "
            "checked"
        )
    answer: dict[str, Any] = _decode(text, write.source, dict)
    return answer


def _lines(found: Sequence[str]) -> str:
    return "\n".join(f"  {line}" for line in found)


# What a failure after a write says to run, in the words of both reports of it.
_SEE_LIVE = "run make github-verify to see what GitHub holds now"

# The two ways a run that fails nowhere ends. Neither says the live settings were
# verified, because they are not read again: the second says what was compared instead.
_NOTHING_WRITTEN = "nothing differs, so nothing was written"
_DONE = (
    "done: the response to every write matches the declaration "
    "(make github-verify reads the live settings)"
)


def _checked(subject: str) -> str:
    """The step reported once the response to the write of `subject` matched."""
    return f"checked the response to the write of {subject}: it matches the declaration"


def _require_match(subject: str, found: Sequence[str]) -> None:
    """Refuse the response to the write of `subject` when it differs from what was
    declared.

    Raises:
        GitHubSettingsError: `found` is not empty. It says what differs, in the lines
            `verify` prints, that `apply` stopped there, and what to run to see what
            GitHub holds.
    """
    if found:
        raise GitHubSettingsError(
            f"ERROR: the response to the write of {subject} differs from the "
            f"declaration, so apply stopped there:\n{_lines(found)}\n{_SEE_LIVE}"
        )


def apply(
    settings: Settings,
    runner: Runner,
    repository: str | None,
    backup: Path,
    *,
    report: Callable[[str], None],
) -> None:
    """Write the declaration to GitHub, back the live state up first, and check what
    each write answered.

    Each step is passed to `report` the moment it completes. Only the part that differs
    is written, and what differs is found by the one read made before the backup. Each
    write is judged by the response GitHub gave to it, which holds what it wrote, and
    no read follows a write, because a read right after a write can still show the old
    state. With auto-merge on, the rulesets are written first, in the order the
    declaration lists them, and apply stops at the first whose response differs from the
    declaration, so auto-merge is never enabled behind a ruleset that did not take. With
    auto-merge off, it is disabled before the rulesets are loosened (see the module
    docstring).

    Raises:
        GitHubSettingsError: the backup path exists or cannot be written (nothing has
            been changed by then), an answer is not the JSON it should be, the response
            to a write differs from the declaration or is empty or not JSON, or a step
            fails after the backup. A failure after the backup names the writes already
            made, the write that was sent when it failed, if there was one, and the
            backup path, whatever its cause.
        CommandError: gh is missing or a call fails before the backup is written.
    """
    base = _base(repository)
    live = read_live(runner, repository, settings.ruleset_names)

    _write_backup(backup, settings, live)
    report(_backed_up(backup, live))

    written: list[str] = []
    in_flight: list[str] = []

    def send(
        write: _Write, shape: Callable[[str, dict[str, Any]], None] | None = None
    ) -> dict[str, Any]:
        """Send one write, recording it first so a failure can say it was attempted.

        The write stays attempted, outcome unknown, until its response has been read and
        `shape`, if given, has accepted it: a response that cannot be read says nothing
        of what was written.
        """
        in_flight.append(write.attempt)
        response = _send(runner, write)
        if shape is not None:
            shape(write.source, response)
        in_flight.clear()
        return response

    def write_ruleset(declared: Mapping[str, Any]) -> None:
        name = str(declared["name"])
        found = live.rulesets[name]
        if not _ruleset_differences(declared, _state_of(found)):
            return
        if found is None:
            write = _Write(
                f"{_CREATE} ruleset {name}", "POST", f"{base}/rulesets", declared
            )
            done = f"created ruleset {name}"
        else:
            write = _Write(
                f"{_UPDATE} ruleset {name}",
                "PUT",
                f"{base}/rulesets/{found.ruleset_id}",
                declared,
            )
            done = f"updated ruleset {name}"
        response = send(write, _validate_live_ruleset)
        written.append(done)
        report(done)
        _require_match(f"ruleset {name}", _ruleset_differences(declared, response))
        report(_checked(f"ruleset {name}"))

    def write_repository() -> None:
        if not _repository_differences(settings.repository, live.repository):
            return
        response = send(
            _Write(f"{_UPDATE} repository settings", "PATCH", base, settings.repository)
        )
        written.append("updated repository settings")
        report("updated repository settings")
        _require_match(
            "the repository settings",
            _repository_differences(settings.repository, response),
        )
        report(_checked("the repository settings"))

    ruleset_steps: list[Callable[[], None]] = [
        partial(write_ruleset, declared) for declared in settings.rulesets
    ]
    steps = (
        [*ruleset_steps, write_repository]
        if settings.repository["allow_auto_merge"]
        else [write_repository, *ruleset_steps]
    )
    try:
        for step in steps:
            step()
    except (CommandError, GitHubSettingsError) as exc:
        unknown = (
            f"attempted, outcome unknown: {in_flight[0]}\n{_SEE_LIVE}\n"
            if in_flight
            else ""
        )
        raise GitHubSettingsError(
            f"{exc}\n"
            f"writes already made: {', '.join(written) or 'none'}\n"
            f"{unknown}"
            f"the live settings from before the first change are saved in {backup}"
        ) from exc
    report(_DONE if written else _NOTHING_WRITTEN)


# ---------------------------------------------------------------------------
# the command line
# ---------------------------------------------------------------------------


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="github_settings",
        description="Verify or apply the GitHub settings a JSON file declares.",
    )
    commands = parser.add_subparsers(dest="command", required=True)

    def common(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "--config", type=Path, required=True, help="the declaration (JSON)"
        )
        command.add_argument(
            "--repo",
            help=f"OWNER/NAME; else ${REPOSITORY_ENV_VAR}; else gh uses the checkout "
            "it runs in",
        )

    common(
        commands.add_parser(
            "verify", help="report every difference from the live settings"
        )
    )
    applying = commands.add_parser(
        "apply", help="write the declaration, and check the response to each write"
    )
    common(applying)
    backup = applying.add_mutually_exclusive_group(required=True)
    backup.add_argument(
        "--backup",
        type=Path,
        help="where to save the live repository settings and rulesets first",
    )
    backup.add_argument(
        "--backup-env",
        metavar="NAME",
        help="read that path from the environment variable NAME, so it is never "
        "written into shell text",
    )
    return parser


def _backup_path(args: argparse.Namespace, environment: Mapping[str, str]) -> Path:
    """Where the backup is saved: the `--backup` path, or what the variable that
    `--backup-env` names holds.

    Raises:
        GitHubSettingsError: the variable is not set, or is empty or only spaces. The
            message names it, and shows the make command that sets it.
    """
    if args.backup is not None:
        path: Path = args.backup
        return path
    name = args.backup_env
    value = environment.get(name)
    if value is None or not value.strip():
        state = "not set" if value is None else "empty"
        raise GitHubSettingsError(
            f"ERROR: the environment variable {name} is {state}; it holds the path of "
            f"the backup, e.g.: make github-apply {name}=<path>\n"
            "The live repository settings and rulesets are saved there before anything "
            "is written."
        )
    return Path(value)


def _report_step(message: str) -> None:
    """Print a step the moment it completes, so a run that stops half way has shown how
    far."""
    print(message, flush=True)


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runner: Runner = subprocess_runner,
) -> int:
    """The command line. Exit 0 when the settings match (or were applied), 1 when
    `verify` finds drift, 2 for a bad declaration, a backup variable that is not set or
    is empty, a failed call, or an `apply` that failed or stopped at a response that
    differs from the declaration.

    `env` is the environment `--repo` and `--backup-env` read, and is the process
    environment when not given.
    """
    args = _parser().parse_args(argv)
    environment = os.environ if env is None else env
    repository = args.repo or environment.get(REPOSITORY_ENV_VAR) or None
    try:
        settings = load_settings(args.config)
        if args.command == "apply":
            backup = _backup_path(args, environment)
            apply(settings, runner, repository, backup, report=_report_step)
            return 0
        found = verify(settings, runner, repository)
    except (GitHubSettingsError, CommandError) as exc:
        print(exc, file=sys.stderr)
        return 2
    if not found:
        print("the live settings match the declaration")
        return 0
    print("the live settings differ from the declaration:")
    for line in found:
        print(f"  {line}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
