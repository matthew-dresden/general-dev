"""The GitHub repository settings and branch ruleset a JSON file declares, verified and applied.

Whether a pull request may merge on its own, by which method, and behind which checks is GitHub
configuration, and configuration nobody wrote down drifts. A JSON file, such as
`config/github-settings.json`, declares it in one place:

- `repository`: the merge methods, the squash commit title and message, auto-merge, and deletion of
  the branch after a merge, each a key of the `PATCH repos/{owner}/{repo}` call;
- `ruleset`: one branch ruleset, in the shape of the rulesets API, with its rules and the status
  checks it requires.

`verify` reads the live settings through `gh api` and reports every difference, so one run shows all
the drift and not only the first. `apply` writes the declaration and then reads it back, and fails
if anything still differs. Order matters when it writes: auto-merge merges a pull request the moment
its required checks pass, so with auto-merge on, the ruleset that requires the checks is written
first, read back and checked, and only then is auto-merge enabled; with auto-merge off, auto-merge
is disabled first and the ruleset is changed after it. Only what differs is written.

Before it writes anything `apply` saves the live state as JSON at a path the caller gives: the live
value of every repository key the declaration names, and the live ruleset (null when none exists
yet), so what it changes can be restored. A path that already exists is refused, never overwritten,
because the earlier backup may be the only copy of a state worth restoring. `apply` reports each
step the moment it completes, and when a step fails it says which writes were already made, which
write it had sent when it failed, whose outcome is unknown, and where the backup is, because a
failure half way leaves GitHub in a state somebody has to understand.

A declaration that turns auto-merge on is refused unless its ruleset would gate it: enforcement
`active`, the target `branch` (a tag or push ruleset gates no merge), `~DEFAULT_BRANCH` among the
refs it includes and no ref excluded at all, and a required status checks rule with at least
one check. GitHub applies an exclude over an include, and a declaration cannot know the
default branch's name, so a literal name or a glob in `exclude` could leave it ungated.
Without those, auto-merge would merge a pull request that nothing checked.

Only rulesets the repository itself holds are considered. An organization ruleset of the same name
is another object and is never read as, or written in place of, the declared one. The listing is one
page, and a full page is refused: the ruleset could be on the next one, and guessing that it does
not exist would create a duplicate.

Comparison is by what the declaration names. A key the API adds, such as an id or a link, is not a
difference. A collection keyed by a name, the rules by type and the required checks by context, is
compared by key and ignores order, and a key live and not declared is a difference there, because
an extra rule or an extra required check changes what can merge. A list of plain strings is
compared as a set of values.

The `gh` runner is injected, so every case is driven with a fake and nothing here touches the
network. The repository comes from `--repo`, else `GITHUB_REPOSITORY`, else gh resolves it from the
checkout it runs in.

    python3 -m gd_kit.github_settings verify --config config/github-settings.json
    python3 -m gd_kit.github_settings apply --config config/github-settings.json --backup <path>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gd_kit.nesting import TOO_DEEP, nests_too_deeply
from gd_kit.runner import REPOSITORY_ENV_VAR, CommandError, Runner, run_checked, subprocess_runner

# The keys of the `repository` object, and the type each holds. Every key is required, so the file
# states every merge decision and none is left to a default.
_BOOLEAN_KEYS = (
    "allow_squash_merge",
    "allow_merge_commit",
    "allow_rebase_merge",
    "allow_auto_merge",
    "delete_branch_on_merge",
)
_STRING_KEYS = ("squash_merge_commit_title", "squash_merge_commit_message")
_REPOSITORY_KEYS = frozenset((*_BOOLEAN_KEYS, *_STRING_KEYS))

_TOP_LEVEL_KEYS = frozenset(("repository", "ruleset"))

_STATUS_CHECKS_RULE = "required_status_checks"

# The verbs a failed write is reported with: what was sent, in the words of the report.
_CREATE = "create"
_UPDATE = "update"

# What a ruleset must say for auto-merge to be safe behind it: it is enforced, it is a branch
# ruleset, and it covers the default branch of the repository, whatever that branch is called.
_ENFORCEMENT_ACTIVE = "active"
_BRANCH_TARGET = "branch"
_DEFAULT_BRANCH_REF = "~DEFAULT_BRANCH"

# The page size asked of the rulesets listing. The listing is not paged through: a full page is
# refused, because the ruleset being looked for might be on the next one.
_RULESETS_PER_PAGE = 100

# The one source of ruleset that is the repository's own, as the listing reports it.
_REPOSITORY_SOURCE = "Repository"


class GitHubSettingsError(RuntimeError):
    """The declaration or an answer from GitHub cannot be used; the message names the cause."""


@dataclass(frozen=True)
class Settings:
    """What the file declares: the repository settings and the one ruleset."""

    repository: dict[str, Any]
    ruleset: dict[str, Any]

    @property
    def ruleset_name(self) -> str:
        return str(self.ruleset["name"])


@dataclass(frozen=True)
class Live:
    """What GitHub answered: the repository, and the ruleset of the declared name if it exists."""

    repository: dict[str, Any]
    ruleset_id: int | None
    ruleset: dict[str, Any] | None


# ---------------------------------------------------------------------------
# the declaration
# ---------------------------------------------------------------------------


def _keys_error(path: Path, where: str, expected: frozenset[str], actual: set[str]) -> str:
    missing = sorted(expected - actual)
    unexpected = sorted(actual - expected)
    return (
        f"ERROR: {path} {where} must declare exactly {', '.join(sorted(expected))}; "
        f"missing: {', '.join(missing) or 'none'}; unexpected: {', '.join(unexpected) or 'none'}"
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
                f"ERROR: {path} repository.{key} must be a boolean, not {repository[key]!r}"
            )
    for key in _STRING_KEYS:
        if not isinstance(repository[key], str):
            raise GitHubSettingsError(
                f"ERROR: {path} repository.{key} must be a string, not {repository[key]!r}"
            )


def _validate_required_checks(path: Path, checks: Any) -> None:
    if not isinstance(checks, list):
        raise GitHubSettingsError(
            f"ERROR: {path} required_status_checks.parameters.required_status_checks must be a list"
        )
    seen: set[str] = set()
    for index, check in enumerate(checks):
        if not isinstance(check, dict) or not isinstance(check.get("context"), str):
            raise GitHubSettingsError(
                f"ERROR: {path} required check {index} must be an object with a string 'context'"
            )
        context = check["context"]
        integration_id = check.get("integration_id")
        if not isinstance(integration_id, int) or isinstance(integration_id, bool):
            raise GitHubSettingsError(
                f"ERROR: {path} required check {context!r} needs an 'integration_id' that is an "
                f"integer, not {integration_id!r}; it binds the check to the app that reports it"
            )
        if context in seen:
            raise GitHubSettingsError(f"ERROR: {path} requires a check more than once: {context!r}")
        seen.add(context)


def _validate_ruleset(path: Path, ruleset: Any) -> None:
    if not isinstance(ruleset, dict):
        raise GitHubSettingsError(f"ERROR: {path} 'ruleset' must be an object")
    name = ruleset.get("name")
    if not isinstance(name, str) or not name.strip():
        raise GitHubSettingsError(f"ERROR: {path} ruleset must have a non-blank 'name'")
    rules = ruleset.get("rules")
    if not isinstance(rules, list):
        raise GitHubSettingsError(f"ERROR: {path} ruleset.rules must be a list of rules")
    seen: set[str] = set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise GitHubSettingsError(f"ERROR: {path} rule {index} must be an object")
        rule_type = rule.get("type")
        if not isinstance(rule_type, str):
            raise GitHubSettingsError(f"ERROR: {path} rule {index} must have a string 'type'")
        if rule_type in seen:
            raise GitHubSettingsError(
                f"ERROR: {path} declares more than one rule of type {rule_type!r}"
            )
        seen.add(rule_type)
        parameters = rule.get("parameters")
        if rule_type == _STATUS_CHECKS_RULE and isinstance(parameters, dict):
            _validate_required_checks(path, parameters.get("required_status_checks", []))


def _validate_gates_auto_merge(path: Path, ruleset: Mapping[str, Any]) -> None:
    """Refuse a ruleset that would not hold back a pull request until its checks pass."""
    prefix = f"ERROR: {path} turns repository.allow_auto_merge on, but"
    if ruleset.get("enforcement") != _ENFORCEMENT_ACTIVE:
        raise GitHubSettingsError(
            f"{prefix} the ruleset enforcement is {ruleset.get('enforcement')!r}, not "
            f"{_ENFORCEMENT_ACTIVE!r}, so it would not stop a pull request from merging"
        )
    if ruleset.get("target") != _BRANCH_TARGET:
        raise GitHubSettingsError(
            f"{prefix} the ruleset target is {ruleset.get('target')!r}, not {_BRANCH_TARGET!r}, "
            "so it would not gate merges into a branch"
        )
    conditions = ruleset.get("conditions")
    ref_name = conditions.get("ref_name") if isinstance(conditions, dict) else None
    included = ref_name.get("include") if isinstance(ref_name, dict) else None
    if not isinstance(included, list) or _DEFAULT_BRANCH_REF not in included:
        raise GitHubSettingsError(
            f"{prefix} the ruleset does not include {_DEFAULT_BRANCH_REF} in "
            "conditions.ref_name.include, so it would not gate merges into the default branch"
        )
    excluded = ref_name.get("exclude", []) if isinstance(ref_name, dict) else []
    if not isinstance(excluded, list) or excluded:
        raise GitHubSettingsError(
            f"{prefix} conditions.ref_name.exclude is not an empty list, and GitHub applies an "
            "exclude over an include, so the ruleset could leave the default branch ungated; "
            "a declaration cannot know the default branch's name, so it must exclude nothing"
        )
    for rule in ruleset["rules"]:
        if rule["type"] != _STATUS_CHECKS_RULE:
            continue
        parameters = rule.get("parameters")
        checks = parameters.get(_STATUS_CHECKS_RULE) if isinstance(parameters, dict) else None
        if not isinstance(checks, list) or not checks:
            raise GitHubSettingsError(
                f"{prefix} the {_STATUS_CHECKS_RULE} rule requires no check; "
                "it must require at least one"
            )
        return
    raise GitHubSettingsError(
        f"{prefix} the ruleset has no {_STATUS_CHECKS_RULE} rule, so nothing would hold a "
        "pull request back until its checks pass"
    )


def _parse_json(text: str, name: str) -> Any:
    """The JSON in `text`, which `name` stands for in an error, and no deeper than the kit walks.

    Whatever is parsed here is later copied, compared, dumped or shown by code that recurses, so a
    document nested past `gd_kit.nesting.MAX_NESTING_DEPTH` is refused now, whether the parser
    read it or gave up on it first, and its content is never put in the message.

    Raises:
        GitHubSettingsError: `text` is not JSON, or is nested too deeply.
    """
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise GitHubSettingsError(f"ERROR: {name} is not valid JSON ({exc})") from exc
    except RecursionError as exc:
        raise GitHubSettingsError(f"ERROR: {name} is {TOO_DEEP}") from exc
    if nests_too_deeply(parsed):
        raise GitHubSettingsError(f"ERROR: {name} is {TOO_DEEP}")
    return parsed


def load_settings(path: Path) -> Settings:
    """The declaration at `path`, once it is known to hold exactly what `apply` can write.

    Raises:
        GitHubSettingsError: the file cannot be read, is not JSON, is nested too deeply
            (`gd_kit.nesting.MAX_NESTING_DEPTH`), or does not have the shape above, or it turns
            auto-merge on behind a ruleset that would not gate it; the message names the first
            thing wrong.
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
    _validate_ruleset(path, parsed["ruleset"])
    if parsed["repository"]["allow_auto_merge"]:
        _validate_gates_auto_merge(path, parsed["ruleset"])
    return Settings(repository=parsed["repository"], ruleset=parsed["ruleset"])


# ---------------------------------------------------------------------------
# the live settings
# ---------------------------------------------------------------------------


def _base(repository: str | None) -> str:
    """The API path of the repository: named, or the placeholders gh fills from its checkout."""
    return f"repos/{repository}" if repository else "repos/{owner}/{repo}"


def _json(runner: Runner, path: str, expected: type) -> Any:
    """The JSON answer of `gh api <path>`, which must be of the `expected` kind."""
    text = run_checked(runner, ["gh", "api", path])
    answer = _parse_json(text, f"the answer of gh api {path}")
    if not isinstance(answer, expected):
        kind = "object" if expected is dict else "list"
        raise GitHubSettingsError(
            f"ERROR: gh api {path} answered {answer!r}; expected a JSON {kind}"
        )
    return answer


def _ruleset_id(listing_path: str, ruleset_name: str, listing: Sequence[Any]) -> int | None:
    """The id of the repository's own ruleset named `ruleset_name`, or None when it has none.

    A ruleset from another source, such as the organization, is skipped. Anything the choice
    depends on that the answer does not carry is refused, naming the field, rather than assumed.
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
                f"ERROR: gh api {listing_path} lists the ruleset {ruleset_name!r} without a "
                f"string 'source_type' (got {source_type!r}), so it cannot tell whether the "
                "repository owns it"
            )
        if source_type != _REPOSITORY_SOURCE:
            continue
        identifier = entry.get("id")
        if not isinstance(identifier, int) or isinstance(identifier, bool):
            raise GitHubSettingsError(
                f"ERROR: gh api {listing_path} lists the ruleset {ruleset_name!r} without an "
                f"'id' that is an integer (got {identifier!r})"
            )
        matches.append(identifier)
    if len(matches) > 1:
        raise GitHubSettingsError(
            f"ERROR: more than one ruleset named {ruleset_name!r} exists; remove the extras so the "
            "name identifies one"
        )
    return matches[0] if matches else None


def _validate_live_ruleset(path: str, ruleset: Mapping[str, Any]) -> None:
    """Refuse a live ruleset the comparison cannot read, naming the field that is wrong."""
    if "rules" not in ruleset:
        return
    rules = ruleset["rules"]
    if not isinstance(rules, list):
        raise GitHubSettingsError(
            f"ERROR: gh api {path} answered a ruleset whose 'rules' is not a list"
        )
    for index, rule in enumerate(rules):
        where = f"rules[{index}]"
        if not isinstance(rule, dict):
            raise GitHubSettingsError(
                f"ERROR: gh api {path} answered a ruleset whose {where} is not an object"
            )
        if not isinstance(rule.get("type"), str):
            raise GitHubSettingsError(
                f"ERROR: gh api {path} answered a ruleset whose {where} has no string 'type'"
            )
        parameters = rule.get("parameters")
        checks = parameters.get(_STATUS_CHECKS_RULE) if isinstance(parameters, dict) else None
        if not isinstance(checks, list):
            continue
        for position, check in enumerate(checks):
            if not isinstance(check, dict):
                raise GitHubSettingsError(
                    f"ERROR: gh api {path} answered a ruleset whose {where} check {position} "
                    "is not an object"
                )
            if not isinstance(check.get("context"), str):
                raise GitHubSettingsError(
                    f"ERROR: gh api {path} answered a ruleset whose {where} check {position} "
                    "has no string 'context'"
                )


def read_live(runner: Runner, repository: str | None, ruleset_name: str) -> Live:
    """The live repository and the ruleset named `ruleset_name`, read-only `gh api` calls.

    Only a ruleset the repository itself holds counts. The listing must fit in one page.

    Raises:
        GitHubSettingsError: an answer is not the JSON it should be or lacks a field the choice of
            ruleset or the comparison needs, the listing page is full, or two of the repository's
            rulesets share the name.
        CommandError: gh is missing or a call fails.
    """
    base = _base(repository)
    repository_answer = _json(runner, base, dict)
    listing_path = f"{base}/rulesets?includes_parents=false&per_page={_RULESETS_PER_PAGE}"
    listing = _json(runner, listing_path, list)
    if len(listing) >= _RULESETS_PER_PAGE:
        raise GitHubSettingsError(
            f"ERROR: gh api {listing_path} answered a full page, so the listing is full at "
            f"{_RULESETS_PER_PAGE} entries and the ruleset {ruleset_name!r} may be beyond it; "
            "remove rulesets that are no longer used so the listing fits in one page"
        )
    ruleset_id = _ruleset_id(listing_path, ruleset_name, listing)
    if ruleset_id is None:
        return Live(repository=repository_answer, ruleset_id=None, ruleset=None)
    ruleset_path = f"{base}/rulesets/{ruleset_id}"
    ruleset = _json(runner, ruleset_path, dict)
    _validate_live_ruleset(ruleset_path, ruleset)
    return Live(repository=repository_answer, ruleset_id=ruleset_id, ruleset=ruleset)


# ---------------------------------------------------------------------------
# comparison
# ---------------------------------------------------------------------------


class _Keyed(dict[str, Any]):
    """A collection compared by key, order ignored, where a key only live is also a difference."""


def _dump(value: Any) -> str:
    return json.dumps(value, sort_keys=True)


def _canonical_rules(rules: Sequence[Mapping[str, Any]]) -> _Keyed:
    """The rules keyed by type, each holding everything but the type, required checks by context."""
    keyed = _Keyed()
    for rule in rules:
        body = {key: value for key, value in rule.items() if key != "type"}
        parameters = body.get("parameters")
        if isinstance(parameters, dict) and isinstance(parameters.get(_STATUS_CHECKS_RULE), list):
            checks = _Keyed({check["context"]: check for check in parameters[_STATUS_CHECKS_RULE]})
            body["parameters"] = {**parameters, _STATUS_CHECKS_RULE: checks}
        keyed[rule["type"]] = body
    return keyed


def _canonical_ruleset(ruleset: Mapping[str, Any]) -> dict[str, Any]:
    return {
        key: _canonical_rules(value) if key == "rules" else value for key, value in ruleset.items()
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
    if isinstance(declared, list) and isinstance(live, list) and _all_strings(declared, live):
        declared, live = sorted(declared), sorted(live)
    if declared != live:
        return [f"{path}: live {_dump(live)}, declared {_dump(declared)}"]
    return []


def _all_strings(*lists: Sequence[Any]) -> bool:
    return all(isinstance(item, str) for items in lists for item in items)


def _repository_differences(settings: Settings, live: Live) -> list[str]:
    return _compare("repository", settings.repository, live.repository)


def _ruleset_differences(settings: Settings, live: Live) -> list[str]:
    path = f"ruleset {settings.ruleset_name}"
    if live.ruleset is None:
        return [f"{path}: does not exist"]
    return _compare(path, _canonical_ruleset(settings.ruleset), _canonical_ruleset(live.ruleset))


def differences(settings: Settings, live: Live) -> list[str]:
    """Every difference between the declaration and the live settings; empty when they match.

    The repository settings come first, then the ruleset, each in the order the file declares
    them. Pure: it reads nothing but its two arguments.
    """
    return [*_repository_differences(settings, live), *_ruleset_differences(settings, live)]


def verify(settings: Settings, runner: Runner, repository: str | None) -> list[str]:
    """Read the live settings and return every difference from the declaration.

    Raises:
        GitHubSettingsError: an answer from GitHub is not the JSON it should be.
        CommandError: gh is missing or a call fails.
    """
    return differences(settings, read_live(runner, repository, settings.ruleset_name))


# ---------------------------------------------------------------------------
# apply
# ---------------------------------------------------------------------------


def _write_backup(backup: Path, settings: Settings, live: Live) -> None:
    """Save what `apply` is about to change: the live value of each declared repository key, and
    the live ruleset (null when none exists). A path that exists is refused, never overwritten."""
    saved = {
        "repository": {
            key: live.repository[key] for key in settings.repository if key in live.repository
        },
        "ruleset": live.ruleset,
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
            f"ERROR: the backup {backup} already exists and was not overwritten; choose a path "
            "that does not exist, or move the earlier backup away; nothing was changed"
        ) from exc
    except OSError as exc:
        raise _cannot_write_backup(backup, exc) from exc


def _cannot_write_backup(backup: Path, exc: OSError) -> GitHubSettingsError:
    return GitHubSettingsError(
        f"ERROR: cannot write the backup {backup} ({exc}); nothing was changed"
    )


def _send(runner: Runner, method: str, path: str, body: Mapping[str, Any]) -> None:
    run_checked(runner, ["gh", "api", "--method", method, path, "--input", "-"], json.dumps(body))


def _lines(found: Sequence[str]) -> str:
    return "\n".join(f"  {line}" for line in found)


def apply(
    settings: Settings,
    runner: Runner,
    repository: str | None,
    backup: Path,
    *,
    report: Callable[[str], None],
) -> None:
    """Write the declaration to GitHub, back the live state up first, and verify the result.

    Each step is passed to `report` the moment it completes. Only the part that differs is
    written. With auto-merge on, the ruleset is written first and read back, and apply stops there
    if it still differs, so auto-merge is never enabled behind a ruleset that did not take. With
    auto-merge off, it is disabled before the ruleset is loosened (see the module docstring).

    Raises:
        GitHubSettingsError: the backup path exists or cannot be written (nothing has been changed
            by then), an answer is not the JSON it should be, or a step fails after the backup. A
            failure after the backup names the writes already made, the write that was sent when
            it failed, if there was one, and the backup path, whatever its cause.
        CommandError: gh is missing or a call fails before the backup is written.
    """
    name = settings.ruleset_name
    base = _base(repository)
    live = read_live(runner, repository, name)

    _write_backup(backup, settings, live)
    if live.ruleset is None:
        report(f"backed up the live repository settings to {backup} (no ruleset {name} exists yet)")
    else:
        report(f"backed up the live repository settings and ruleset {name} to {backup}")

    written: list[str] = []
    in_flight: list[str] = []

    def send(attempt: str, method: str, path: str, body: Mapping[str, Any]) -> None:
        """Send one write, recording it first so a failure can say it was attempted."""
        in_flight.append(attempt)
        _send(runner, method, path, body)
        in_flight.clear()

    def write_ruleset() -> None:
        if not _ruleset_differences(settings, live):
            return
        if live.ruleset_id is None:
            send(f"{_CREATE} ruleset {name}", "POST", f"{base}/rulesets", settings.ruleset)
            done = f"created ruleset {name}"
        else:
            send(
                f"{_UPDATE} ruleset {name}",
                "PUT",
                f"{base}/rulesets/{live.ruleset_id}",
                settings.ruleset,
            )
            done = f"updated ruleset {name}"
        written.append(done)
        report(done)
        remaining = _ruleset_differences(settings, read_live(runner, repository, name))
        if remaining:
            raise GitHubSettingsError(
                f"ERROR: ruleset {name} still differs after it was written, so nothing that "
                f"follows it was written:\n{_lines(remaining)}"
            )
        report(f"read ruleset {name} back: it matches the declaration")

    def write_repository() -> None:
        if not _repository_differences(settings, live):
            return
        send(f"{_UPDATE} repository settings", "PATCH", base, settings.repository)
        written.append("updated repository settings")
        report("updated repository settings")

    steps = (
        (write_ruleset, write_repository)
        if settings.repository["allow_auto_merge"]
        else (write_repository, write_ruleset)
    )
    try:
        for step in steps:
            step()
        remaining = verify(settings, runner, repository)
        if remaining:
            raise GitHubSettingsError(
                f"ERROR: the live settings still differ after apply:\n{_lines(remaining)}"
            )
    except (CommandError, GitHubSettingsError) as exc:
        unknown = (
            f"attempted, outcome unknown: {in_flight[0]}\n"
            "run make github-verify to see what GitHub holds now\n"
            if in_flight
            else ""
        )
        raise GitHubSettingsError(
            f"{exc}\n"
            f"writes already made: {', '.join(written) or 'none'}\n"
            f"{unknown}"
            f"the live settings from before the first change are saved in {backup}"
        ) from exc
    report("verified: the live settings match the declaration")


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
        command.add_argument("--config", type=Path, required=True, help="the declaration (JSON)")
        command.add_argument(
            "--repo",
            help=f"OWNER/NAME; else ${REPOSITORY_ENV_VAR}; else gh uses the checkout it runs in",
        )

    common(commands.add_parser("verify", help="report every difference from the live settings"))
    applying = commands.add_parser("apply", help="write the declaration, then verify it")
    common(applying)
    applying.add_argument(
        "--backup",
        type=Path,
        required=True,
        help="where to save the live repository settings and ruleset first",
    )
    return parser


def _report_step(message: str) -> None:
    """Print a step the moment it completes, so a run that stops half way has shown how far."""
    print(message, flush=True)


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    runner: Runner = subprocess_runner,
) -> int:
    """The command line. Exit 0 when the settings match (or were applied), 1 when `verify` finds
    drift, 2 for a bad declaration, a failed call, or an `apply` that failed or left a difference.
    """
    args = _parser().parse_args(argv)
    environment = os.environ if env is None else env
    repository = args.repo or environment.get(REPOSITORY_ENV_VAR) or None
    try:
        settings = load_settings(args.config)
        if args.command == "apply":
            apply(settings, runner, repository, args.backup, report=_report_step)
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
