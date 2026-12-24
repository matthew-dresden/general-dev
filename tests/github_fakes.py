"""The declarations, the `gh api` stand-in and the words of `apply` the GitHub settings
tests share.

A declaration holds the repository settings and a list of rulesets: one that protects
the default branch and, when a case asks for it, one that protects the release tags.
`FakeGitHub` keeps a repository and its rulesets the way the API would, records every
call, and touches no network. The two constants and two functions after it are what
`apply` says about the response to a write, so the cases that read its output say each
sentence once. Like `tests/release_fakes.py`, this is a sibling module under `tests/`
that pytest's prepend import mode makes importable by name.
"""

from __future__ import annotations

import copy
import json
import subprocess
from collections.abc import Collection, Sequence
from pathlib import Path
from typing import Any

from gd_kit.github_settings import Settings
from release_fakes import completed

ACTIONS_APP_ID = 15368
BRANCH_RULESET = "protect-default"
TAG_RULESET = "release-tags"
TAG_PATTERN = "refs/tags/v*"
OWNER_NAME = "owner/name"
# What the listing asks for: the repository own rulesets only, at the largest page.
LISTING = "/rulesets?includes_parents=false&per_page=100"
# The id the first declared ruleset has live; the next one has the one after it.
FIRST_RULESET_ID = 7


def branch_ruleset() -> dict[str, Any]:
    """A branch ruleset that gates auto-merge, in the shape of
    `config/github-settings.json`."""
    return {
        "name": BRANCH_RULESET,
        "target": "branch",
        "enforcement": "active",
        "conditions": {"ref_name": {"exclude": [], "include": ["~DEFAULT_BRANCH"]}},
        "bypass_actors": [],
        "rules": [
            {"type": "deletion"},
            {"type": "non_fast_forward"},
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 0,
                    "required_reviewers": [],
                    "allowed_merge_methods": ["squash", "merge"],
                },
            },
            {
                "type": "required_status_checks",
                "parameters": {
                    "strict_required_status_checks_policy": False,
                    "do_not_enforce_on_create": False,
                    "required_status_checks": [
                        {"context": "lint", "integration_id": ACTIONS_APP_ID},
                        {"context": "test", "integration_id": ACTIONS_APP_ID},
                    ],
                },
            },
        ],
    }


def tag_ruleset() -> dict[str, Any]:
    """A tag ruleset that forbids moving or deleting a release tag, and allows creating
    one."""
    return {
        "name": TAG_RULESET,
        "target": "tag",
        "enforcement": "active",
        "conditions": {"ref_name": {"exclude": [], "include": [TAG_PATTERN]}},
        "bypass_actors": [],
        "rules": [{"type": "update"}, {"type": "deletion"}],
    }


def declared(*, tag: bool = False) -> dict[str, Any]:
    """A complete declaration: the branch ruleset, then the tag ruleset when `tag` is
    set."""
    return {
        "repository": {
            "allow_squash_merge": True,
            "allow_merge_commit": False,
            "allow_rebase_merge": False,
            "squash_merge_commit_title": "PR_TITLE",
            "squash_merge_commit_message": "BLANK",
            "allow_auto_merge": True,
            "delete_branch_on_merge": True,
        },
        "rulesets": [branch_ruleset(), *([tag_ruleset()] if tag else [])],
    }


# What `apply` says when every write it made has been compared with the response to it.
APPLY_DONE = (
    "done: the response to every write matches the declaration "
    "(make github-verify reads the live settings)"
)

# What `apply` prints when something differs in the response to a write, and what it
# tells the person to run: both are the words of the error, so a case can say them once.
SEE_LIVE = "run make github-verify to see what GitHub holds now"


def checked(subject: str) -> str:
    """The step `apply` reports once the response to the write of `subject` matched."""
    return f"checked the response to the write of {subject}: it matches the declaration"


def differs(subject: str) -> str:
    """How the error opens when the response to the write of `subject` did not match."""
    return (
        f"the response to the write of {subject} differs from the declaration, so "
        "apply stopped there:"
    )


def write_config(root: Path, declaration: dict[str, Any] | None = None) -> Path:
    path = root / "github-settings.json"
    path.write_text(
        json.dumps(declared() if declaration is None else declaration), encoding="utf-8"
    )
    return path


def settings_of(declaration: dict[str, Any] | None = None) -> Settings:
    """The `Settings` a declaration holds, built without the loader's checks."""
    declaration = declared() if declaration is None else declaration
    return Settings(
        repository=declaration["repository"], rulesets=tuple(declaration["rulesets"])
    )


def _as_listed_live(ruleset: dict[str, Any], identifier: int) -> dict[str, Any]:
    """`ruleset` with what the API adds when it answers: ids, links, and a parameter
    object."""
    live = copy.deepcopy(ruleset)
    for rule in live["rules"]:
        if rule["type"] == "update":
            rule["parameters"] = {"update_allows_fetch_and_merge": False}
    return {
        **live,
        "id": identifier,
        "node_id": f"RRS_{identifier}",
        "source": OWNER_NAME,
        "source_type": "Repository",
        "current_user_can_bypass": "never",
        "created_at": "2026-01-01T00:00:00.000Z",
        "updated_at": "2026-01-01T00:00:00.000Z",
        "_links": {"self": {"href": f"https://example.test/{identifier}"}},
    }


class FakeGitHub:
    """A stateful stand-in for `gh api`: one repository and its rulesets, every call
    recorded.

    Each ruleset of the declaration exists live, with what the API adds to it, unless
    the case says otherwise: `ruleset_present=False` leaves every one out, and `absent`
    names those to leave out.

    A write answers with what it wrote, the repository or the ruleset as it now stands,
    as the API does. Three options make GitHub misbehave in the ways a run can meet:

    - `ignore_writes` (every write) and `ignore_repository_writes` (the repository
      only): the write is acknowledged and changes nothing, so the answer shows the
      state from before it. A create that changes nothing answers an object that holds
      only an id, since there is no earlier state to show.
    - `stale_reads`: a read made after the first write still shows the state from
      before it, while the writes land, as a read right after a write has been seen to
      do. A `verify` run later would match.
    - `write_answer`: every write lands and is acknowledged, but what it prints is this
      text, however far it is from JSON.
    """

    def __init__(
        self,
        declaration: dict[str, Any] | None = None,
        *,
        ruleset_present: bool = True,
        absent: Collection[str] = (),
        fail: str | None = None,
        missing: bool = False,
        ignore_writes: bool = False,
        ignore_repository_writes: bool = False,
        stale_reads: bool = False,
        write_answer: str | None = None,
        backup: Path | None = None,
    ) -> None:
        declaration = copy.deepcopy(declared() if declaration is None else declaration)
        self.repository: dict[str, Any] = {
            **declaration["repository"],
            "id": 1,
            "full_name": OWNER_NAME,
            "default_branch": "main",
        }
        self.rulesets: dict[int, dict[str, Any]] = {}
        for offset, ruleset in enumerate(declaration["rulesets"]):
            if ruleset_present and ruleset["name"] not in absent:
                identifier = FIRST_RULESET_ID + offset
                self.rulesets[identifier] = _as_listed_live(ruleset, identifier)
        self.fail = fail
        self.missing = missing
        self.ignore_writes = ignore_writes
        self.ignore_repository_writes = ignore_repository_writes
        self.stale_reads = stale_reads
        self.write_answer = write_answer
        self.backup = backup
        self.backup_existed_at_first_write: bool | None = None
        self.calls: list[list[str]] = []
        self.bodies: list[Any] = []
        # What a read shows once `stale_reads` is set and a write has been made: the
        # repository and the rulesets as they were before that first write.
        self._stale: tuple[dict[str, Any], dict[int, dict[str, Any]]] | None = None

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None
    ) -> subprocess.CompletedProcess[str]:
        command = list(argv)
        self.calls.append(command)
        if self.missing:
            raise FileNotFoundError(command[0])
        assert command[:2] == ["gh", "api"], command
        write = "--method" in command
        method = command[command.index("--method") + 1] if write else "GET"
        path = command[command.index("--input") - 1] if write else command[-1]
        if write:
            assert command[-2:] == ["--input", "-"], command
            assert stdin is not None
            self.bodies.append(json.loads(stdin))
            if self.backup_existed_at_first_write is None and self.backup is not None:
                self.backup_existed_at_first_write = self.backup.is_file()
            if self.stale_reads and self._stale is None:
                self._stale = (
                    copy.deepcopy(self.repository),
                    copy.deepcopy(self.rulesets),
                )
        if self.fail is not None and self.fail in f"{method} {path}":
            return completed(command, 4, err=f"{method} {path} refused")
        answer = self._answer(method, path, stdin)
        if write and self.write_answer is not None:
            return completed(command, out=self.write_answer)
        return completed(command, out=json.dumps(answer))

    def _seen(self) -> tuple[dict[str, Any], dict[int, dict[str, Any]]]:
        """What a read shows: the settings now, or, when the reads are stale and a write
        has been made, the settings as they were before the first write."""
        if self._stale is not None:
            return self._stale
        return self.repository, self.rulesets

    def _answer(self, method: str, path: str, stdin: str | None) -> Any:
        base = (
            f"repos/{OWNER_NAME}"
            if f"repos/{OWNER_NAME}" in path
            else "repos/{owner}/{repo}"
        )
        relative = path.removeprefix(base)
        repository_seen, rulesets_seen = self._seen()
        if relative == "" and method == "GET":
            return repository_seen
        if relative == "" and method == "PATCH":
            if not (self.ignore_writes or self.ignore_repository_writes):
                self.repository.update(json.loads(str(stdin)))
            return self.repository
        if relative == LISTING:
            return [
                {"id": key, "name": value["name"], "source_type": value["source_type"]}
                for key, value in rulesets_seen.items()
            ]
        if relative == "/rulesets" and method == "POST":
            new_id = max([0, *self.rulesets]) + 1
            if self.ignore_writes:
                return {"id": new_id}
            self.rulesets[new_id] = _as_listed_live(json.loads(str(stdin)), new_id)
            return self.rulesets[new_id]
        ruleset_id = int(relative.removeprefix("/rulesets/"))
        if method == "GET":
            return rulesets_seen[ruleset_id]
        assert method == "PUT", (method, path)
        if not self.ignore_writes:
            self.rulesets[ruleset_id] = {
                **self.rulesets[ruleset_id],
                **json.loads(str(stdin)),
            }
        return self.rulesets[ruleset_id]

    def read_answers(self, base: str = "repos/{owner}/{repo}") -> dict[str, str]:
        """The text each read `apply` makes would print, by the path read: the
        repository, the listing and each ruleset, for a stand-in `gh` that keeps no
        state."""
        paths = [
            base,
            f"{base}{LISTING}",
            *[f"{base}/rulesets/{identifier}" for identifier in self.rulesets],
        ]
        return {path: self(["gh", "api", path]).stdout for path in paths}

    def settle(self) -> None:
        """Let a read show the state as it is now: the lag of `stale_reads` is over."""
        self._stale = None
        self.stale_reads = False

    def writes(self) -> list[str]:
        """`METHOD path` of every write, in order."""
        return [
            f"{call[call.index('--method') + 1]} {call[call.index('--input') - 1]}"
            for call in self.calls
            if "--method" in call
        ]

    def reads_after_the_last_write(self) -> list[str]:
        """The path of every read made after the last write, in order.

        A case that expects a run to have stopped at a write asserts this is empty. It
        raises, and so fails the case, when no write was made, because a run that wrote
        nothing has no last write to stop at.
        """
        last_write = max(at for at, call in enumerate(self.calls) if "--method" in call)
        return [call[-1] for call in self.calls[last_write + 1 :]]

    def live_ruleset(self, name: str = BRANCH_RULESET) -> dict[str, Any]:
        """The live ruleset called `name`, which must exist exactly once."""
        (found,) = [
            ruleset for ruleset in self.rulesets.values() if ruleset["name"] == name
        ]
        return found

    def live_id(self, name: str) -> int:
        """The id the live ruleset called `name` has."""
        return int(self.live_ruleset(name)["id"])
