"""`make verify-container` reports a GitHub token that no declared entry owns, by its
kind and never by its value.

A container's `~/.git-credentials` and `gh`'s `hosts.yml` hold tokens on purpose: a push
copies the token of each account the profile declares into them. So a token is not a
finding. What is one is a token in an entry the profile does not declare: a credential
line for an account that is not the profile's, or for another host, or with a token
where the user name belongs, and the same in `hosts.yml` (an account the profile does
not sign `gh` in as, or the account `gh` uses when that is not a declared one).

The check runs inside the container and answers with the prefixes it found, so the value
never leaves it. These cases run the real script over a container in a folder
(`tests/profile_push_support.py`) for each of the six prefixes GitHub issues, and plant
generated tokens where the real ones would be. Each case reads the report of
`verify_profile` or the output of the commands, so what is pinned is what a person sees.
"""

from __future__ import annotations

import logging
import re
import shlex
import shutil
import subprocess
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config.profile_checks import Check
from gd_kit import secrets_scan
from gd_kit.profile import Profile
from profile_push_support import (
    FakeContainer,
    TokenCheckAnswering,
    VerifyReported,
    a_container,
    a_mac,
    module,
    profile_of,
    push_profile,
    said_in,
    verify_profile,
)
from profile_support import TEMPLATES
from push_wire_support import machines, profile_on_disk, run_profile_command
from token_samples_support import a_github_token, a_token

PREFIXES = ("ghp_", "gho_", "ghu_", "ghs_", "ghr_", "github_pat_")

CREDENTIALS = ".git-credentials"
HOSTS = ".config/gh/hosts.yml"
CREDENTIALS_ITEM = "no undeclared token in ~/.git-credentials"
HOSTS_ITEM = "no undeclared token in ~/.config/gh/hosts.yml"
OTHER_HOSTS_ITEM = "no undeclared token in another host of ~/.config/gh/hosts.yml"
ITEMS = (CREDENTIALS_ITEM, HOSTS_ITEM, OTHER_HOSTS_ITEM)

UNDECLARED = "is in the container and the profile does not declare it"
# What a check that cannot run says, and the exit status of each way it cannot.
NOT_A_FILE = "could not be checked: the path is not a readable file"
NO_TOOL = "could not be checked: the container lacks awk, tr or cmp"
NOT_UNDERSTOOD = "could not be checked: the container's answer was not understood"
FILE_STATUS = 31
TOOL_STATUS = 32
AWK_STATUS = 33
BYTES_STATUS = 34
AWK_FAILED = (
    f"could not be checked (the check exited {AWK_STATUS}): awk failed in the container"
)
BYTES_FAILED = (
    f"could not be checked (the check exited {BYTES_STATUS}): the file holds a NUL "
    "byte, or tr or cmp failed in the container"
)

PUSH = "profile-push"
VERIFY = "profile-verify"
DIFF = "profile-diff"

# The name the token check gives its script, which is how a case finds its command.
TOKEN_SCRIPT_NAME = "token-check"


def _problem(prefix: str) -> str:
    return (
        f"holds a github token, prefix {prefix}, in an entry the profile does not "
        "declare"
    )


def _outcome(report: VerifyReported, item: str) -> str | None:
    """None when `item` passed, and its problem when it failed.

    The item is in the report once, as a pass or as a failure, or this fails.
    """
    failed = [found.problem for found in report.findings if found.item == item]
    asked = len(failed) + report.passed.count(item)
    assert asked == 1, f"{item!r} is in the report {asked} times: {report.lines()}"
    return failed[0] if failed else None


def _hosts_yml(
    accounts: Mapping[str, str],
    *,
    active: str | None,
    active_token: str | None = None,
    after: str = "",
) -> str:
    """A `hosts.yml` in the shape `gh` writes it: each signed-in account under `users`,
    then the token of the active account and its name at the level of the host. `after`
    is whatever follows, such as the block of another host."""
    lines = ["github.com:", "    git_protocol: https", "    users:"]
    for user, token in accounts.items():
        lines += [f"        {user}:", f"            oauth_token: {token}"]
    if active_token is not None:
        lines.append(f"    oauth_token: {active_token}")
    if active is not None:
        lines.append(f"    user: {active}")
    return "\n".join(lines) + "\n" + after


def _credential_lines(*pairs: tuple[str, str], host: str = "github.com") -> str:
    """The text of a credentials file: one line for each (user, password)."""
    return "".join(f"https://{user}:{password}@{host}\n" for user, password in pairs)


def _append(container: FakeContainer, name: str, text: str) -> None:
    container.write(name, container.read(name) + text)


@pytest.fixture(scope="module")
def _pushed_once(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Profile, FakeContainer]:
    """A container the fixture profile was pushed into: the credentials of the two
    accounts it declares, and `hosts.yml` signed in as both."""
    profile = profile_of()
    mac, values = a_mac(token_prefix="gho_")
    container = a_container(tmp_path_factory.mktemp("container"), values)
    push_profile(profile, container, mac)
    return profile, container


@pytest.fixture
def pushed(
    _pushed_once: tuple[Profile, FakeContainer],
) -> Iterator[tuple[Profile, FakeContainer]]:
    """The pushed container, with the two files a case changes put back as the push
    wrote them."""
    profile, container = _pushed_once
    written = {name: container.read(name) for name in (CREDENTIALS, HOSTS)}
    yield profile, container
    for name, text in written.items():
        container.write(name, text)


# ---------------------------------------------------------------------------
# a container the profile owns holds no undeclared token
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_container_that_was_just_pushed_with_tokens_of_every_kind_passes(
    tmp_path: Path, prefix: str
) -> None:
    """The tokens a push copies are token-shaped, so what passes here is what a real
    push leaves."""
    profile = profile_of()
    mac, values = a_mac(token_prefix=prefix)
    container = a_container(tmp_path, values)
    push_profile(profile, container, mac)
    for name in (CREDENTIALS, HOSTS):
        assert prefix in container.read(name), f"the push wrote no {prefix} to {name}"

    report = verify_profile(profile, container)

    assert [_outcome(report, item) for item in ITEMS] == [None] * len(ITEMS)
    assert report.ok, report.lines()


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_declared_accounts_own_token_is_not_a_finding_whatever_its_prefix(
    pushed: tuple[Profile, FakeContainer], prefix: str
) -> None:
    profile, container = pushed
    container.write(
        CREDENTIALS,
        _credential_lines(
            ("personal-user", a_github_token(prefix)),
            ("work-user", a_github_token(prefix)),
        ),
    )
    container.write(
        HOSTS,
        _hosts_yml(
            {
                "personal-user": a_github_token(prefix),
                "work-user": a_github_token(prefix),
            },
            active="personal-user",
            active_token=a_github_token(prefix),
        ),
    )

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) is None
    assert _outcome(report, HOSTS_ITEM) is None
    assert report.ok, report.lines()


@pytest.mark.parametrize("path", ["", "/org/repository"], ids=["no path", "a path"])
def test_a_declared_account_is_still_declared_when_its_line_names_a_repository(
    pushed: tuple[Profile, FakeContainer], path: str
) -> None:
    profile, container = pushed
    container.write(
        CREDENTIALS,
        f"https://personal-user:{a_github_token('ghs_')}@github.com{path}\n"
        f"https://work-user:{a_github_token('ghs_')}@github.com\n",
    )

    assert _outcome(verify_profile(profile, container), CREDENTIALS_ITEM) is None


@pytest.mark.parametrize("path", ["/{}", "/org/{}.git", "/org/repository?ref={}"])
def test_a_token_in_the_path_of_a_declared_line_is_reported_by_prefix(
    pushed: tuple[Profile, FakeContainer], path: str
) -> None:
    """Only the password of a declared account is the profile's. What follows it on the
    line is not what a push writes."""
    profile, container = pushed
    container.write(
        CREDENTIALS,
        f"https://personal-user:{a_github_token('ghp_')}@github.com"
        f"{path.format(a_github_token('ghr_'))}\n"
        f"https://work-user:{a_github_token('ghp_')}@github.com\n",
    )

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) == _problem("ghr_")


def test_blank_lines_inside_the_block_of_github_com_do_not_end_the_block(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    """A blank line that ended the block would leave the lines after it to the other
    hosts, whose tokens are all findings, and the pushed container holds a token in
    every one of them."""
    profile, container = pushed
    lines = container.read(HOSTS).splitlines()
    assert len(lines) > 4, "the pushed file is too short to hold blank lines"
    container.write(
        HOSTS, lines[0] + "\n" + "".join(f"\n{line}\n\n" for line in lines[1:])
    )

    report = verify_profile(profile, container)

    assert [_outcome(report, item) for item in ITEMS] == [None] * len(ITEMS)


@pytest.mark.parametrize("where", ["credentials", "hosts"])
def test_a_declared_entry_is_declared_when_its_lines_end_with_a_carriage_return(
    pushed: tuple[Profile, FakeContainer], where: str
) -> None:
    profile, container = pushed
    if where == "credentials":
        name, text = (
            CREDENTIALS,
            _credential_lines(
                ("personal-user", a_github_token("ghs_")),
                ("work-user", a_github_token("ghs_")),
            ),
        )
    else:
        name, text = (
            HOSTS,
            _hosts_yml(
                {
                    "personal-user": a_github_token("ghp_"),
                    "work-user": a_github_token("ghp_"),
                },
                active="personal-user",
                active_token=a_github_token("ghp_"),
            ),
        )
    container.write(name, text.replace("\n", "\r\n"))

    report = verify_profile(profile, container)

    assert [_outcome(report, item) for item in ITEMS] == [None] * len(ITEMS)


@pytest.mark.parametrize("where", ["credentials", "hosts"])
def test_an_undeclared_token_is_reported_when_the_lines_end_with_a_carriage_return(
    pushed: tuple[Profile, FakeContainer], where: str
) -> None:
    profile, container = pushed
    _plant(container, where, a_github_token("ghs_"))
    name = CREDENTIALS if where == "credentials" else HOSTS
    container.write(name, container.read(name).replace("\n", "\r\n"))

    report = verify_profile(profile, container)

    item = CREDENTIALS_ITEM if where == "credentials" else HOSTS_ITEM
    assert _outcome(report, item) == _problem("ghs_")


# ---------------------------------------------------------------------------
# ~/.git-credentials
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_token_of_an_account_the_profile_does_not_declare_is_reported_by_prefix(
    pushed: tuple[Profile, FakeContainer], prefix: str
) -> None:
    profile, container = pushed
    token = a_github_token(prefix)
    _append(container, CREDENTIALS, f"https://old-user:{token}@github.com\n")

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) == _problem(prefix)
    assert _outcome(report, HOSTS_ITEM) is None
    lines = report.lines()
    assert f"FAIL {CREDENTIALS_ITEM}: {_problem(prefix)}" in lines
    assert f"FAIL git.accounts old-user: {UNDECLARED}" in lines
    assert token not in "\n".join(lines)


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_token_where_the_user_name_belongs_is_reported_by_prefix(
    pushed: tuple[Profile, FakeContainer], prefix: str
) -> None:
    profile, container = pushed
    token = a_github_token(prefix)
    _append(container, CREDENTIALS, f"https://{token}:x-oauth-basic@github.com\n")

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) == _problem(prefix)
    assert f"FAIL git.accounts (unrecognized): {UNDECLARED}" in report.lines()
    assert token not in "\n".join(report.lines())


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_token_on_a_line_for_another_host_is_reported_by_prefix(
    pushed: tuple[Profile, FakeContainer], prefix: str
) -> None:
    profile, container = pushed
    _append(
        container,
        CREDENTIALS,
        _credential_lines(
            ("personal-user", a_github_token(prefix)), host="ghe.example.invalid"
        ),
    )

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) == _problem(prefix)
    assert not [f for f in report.findings if f.item.startswith("git.accounts")], (
        "the collector reads no line for another host, so the accounts are unchanged"
    )


def test_a_line_that_is_not_a_credential_url_is_read_as_text(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    _append(container, CREDENTIALS, f"{a_github_token('ghs_')}\n")

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) == _problem("ghs_")


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_string_that_only_begins_with_a_prefix_is_not_a_finding(
    pushed: tuple[Profile, FakeContainer], prefix: str
) -> None:
    profile, container = pushed
    _append(
        container,
        CREDENTIALS,
        _credential_lines(("old-user", prefix + "abc"), ("other-user", prefix))
        + f"{prefix}{a_token('', 19)}\n",
    )

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) is None


def test_a_token_of_another_service_is_not_a_finding_here(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    _append(
        container, CREDENTIALS, _credential_lines(("old-user", a_token("glpat-", 20)))
    )

    assert _outcome(verify_profile(profile, container), CREDENTIALS_ITEM) is None


# ---------------------------------------------------------------------------
# ~/.config/gh/hosts.yml
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_token_of_an_account_gh_is_not_declared_to_use_is_reported_by_prefix(
    pushed: tuple[Profile, FakeContainer], prefix: str
) -> None:
    profile, container = pushed
    token = a_github_token(prefix)
    container.write(
        HOSTS,
        _hosts_yml(
            {
                "personal-user": a_token("gho_", 36),
                "work-user": a_token("gho_", 36),
                "stranger": token,
            },
            active="personal-user",
            active_token=a_token("gho_", 36),
        ),
    )

    report = verify_profile(profile, container)

    assert _outcome(report, HOSTS_ITEM) == _problem(prefix)
    assert _outcome(report, CREDENTIALS_ITEM) is None
    assert f"FAIL {HOSTS_ITEM}: {_problem(prefix)}" in report.lines()
    assert f"FAIL gh.accounts stranger: {UNDECLARED}" in report.lines()
    assert token not in "\n".join(report.lines())


@pytest.mark.parametrize("prefix", PREFIXES)
def test_the_token_of_the_active_account_is_judged_by_the_account_it_names(
    pushed: tuple[Profile, FakeContainer], prefix: str
) -> None:
    profile, container = pushed
    container.write(
        HOSTS,
        _hosts_yml(
            {"personal-user": a_token("gho_", 36), "work-user": a_token("gho_", 36)},
            active="stranger",
            active_token=a_github_token(prefix),
        ),
    )

    assert _outcome(verify_profile(profile, container), HOSTS_ITEM) == _problem(prefix)


def test_a_token_of_the_active_account_with_no_name_has_no_declared_owner(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    container.write(
        HOSTS,
        _hosts_yml(
            {"personal-user": a_token("gho_", 36), "work-user": a_token("gho_", 36)},
            active=None,
            active_token=a_github_token("gho_"),
        ),
    )

    assert _outcome(verify_profile(profile, container), HOSTS_ITEM) == _problem("gho_")


def test_the_name_of_the_active_account_may_come_before_its_token(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    container.write(
        HOSTS,
        "github.com:\n"
        "    user: personal-user\n"
        f"    oauth_token: {a_github_token('gho_')}\n"
        "    users:\n"
        f"        personal-user:\n            oauth_token: {a_github_token('gho_')}\n"
        f"        work-user:\n            oauth_token: {a_github_token('gho_')}\n",
    )

    assert _outcome(verify_profile(profile, container), HOSTS_ITEM) is None


def test_a_token_is_undeclared_when_it_is_the_name_of_the_account(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    pasted = a_github_token("ghp_")
    container.write(
        HOSTS,
        _hosts_yml(
            {"personal-user": a_token("gho_", 36), pasted: "x"},
            active="personal-user",
            active_token=a_token("gho_", 36),
        ),
    )

    report = verify_profile(profile, container)

    assert _outcome(report, HOSTS_ITEM) == _problem("ghp_")
    assert pasted not in "\n".join(report.lines())


def test_a_profile_that_does_not_sign_gh_in_declares_no_account_in_hosts_yml(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    _, container = pushed
    profile = profile_of((("github", "gh"), False))
    container.write(
        HOSTS,
        _hosts_yml(
            {"personal-user": a_github_token("gho_")},
            active="personal-user",
            active_token=a_github_token("gho_"),
        ),
    )

    assert _outcome(verify_profile(profile, container), HOSTS_ITEM) == _problem("gho_")


def _block_of(host: str, *, account: str, prefix: str) -> str:
    """The block of `host` in a `hosts.yml`, signed in as `account` with tokens of the
    kind `prefix` names."""
    return (
        f"{host}:\n"
        "    users:\n"
        f"        {account}:\n            oauth_token: {a_github_token(prefix)}\n"
        f"    oauth_token: {a_github_token(prefix)}\n"
        f"    user: {account}\n"
    )


@pytest.mark.parametrize("position", ["after", "before"])
@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_token_in_the_block_of_another_host_is_reported_by_prefix(
    pushed: tuple[Profile, FakeContainer], prefix: str, position: str
) -> None:
    """A profile declares accounts for `github.com` only, so nothing in the block of
    another host is declared, not even an account that has the name of one that is."""
    profile, container = pushed
    other = _block_of("ghe.example.invalid", account="personal-user", prefix=prefix)
    own = container.read(HOSTS)
    container.write(HOSTS, own + other if position == "after" else other + own)

    report = verify_profile(profile, container)

    assert _outcome(report, OTHER_HOSTS_ITEM) == _problem(prefix)
    assert _outcome(report, HOSTS_ITEM) is None


def test_a_block_of_another_host_that_holds_no_token_is_no_finding(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    other = (
        "ghe.example.invalid:\n    users:\n        someone:\n"
        f"            oauth_token: {a_token('', 36)}\n    user: someone\n"
    )
    _append(container, HOSTS, other)

    report = verify_profile(profile, container)

    assert [_outcome(report, item) for item in ITEMS] == [None] * len(ITEMS)


def test_a_token_that_is_the_name_of_a_host_is_reported_by_prefix(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    _append(container, HOSTS, f"{a_github_token('ghr_')}:\n    user: someone\n")

    report = verify_profile(profile, container)

    assert _outcome(report, OTHER_HOSTS_ITEM) == _problem("ghr_")


@pytest.mark.parametrize(
    ("where", "item", "prefix"),
    [("inside", HOSTS_ITEM, "ghp_"), ("outside", OTHER_HOSTS_ITEM, "ghs_")],
)
def test_a_token_in_a_comment_is_reported_where_the_comment_stands(
    pushed: tuple[Profile, FakeContainer], where: str, item: str, prefix: str
) -> None:
    profile, container = pushed
    lines = container.read(HOSTS).splitlines()
    comment = f"# {a_github_token(prefix)}"
    held = (
        [lines[0], f"    {comment}", *lines[1:]]
        if where == "inside"
        else [comment, *lines]
    )
    container.write(HOSTS, "\n".join(held) + "\n")

    report = verify_profile(profile, container)

    assert _outcome(report, item) == _problem(prefix)


# ---------------------------------------------------------------------------
# one line for each file
# ---------------------------------------------------------------------------


def test_every_token_of_a_file_is_one_finding_that_names_each_prefix_once(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    _append(
        container,
        CREDENTIALS,
        _credential_lines(
            ("old-user", a_github_token("ghs_")),
            ("older-user", a_github_token("ghp_")),
            ("oldest-user", a_github_token("ghs_")),
        ),
    )

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) == (
        "holds github tokens, prefixes ghp_, ghs_, in entries the profile does not "
        "declare"
    )
    assert [f.item for f in report.findings].count(CREDENTIALS_ITEM) == 1


def test_each_file_has_a_finding_of_its_own(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    _append(
        container, CREDENTIALS, _credential_lines(("old-user", a_github_token("ghs_")))
    )
    container.write(
        HOSTS,
        _hosts_yml(
            {"personal-user": a_token("gho_", 36), "stranger": a_github_token("ghr_")},
            active="personal-user",
            active_token=a_token("gho_", 36),
        ),
    )

    report = verify_profile(profile, container)

    assert _outcome(report, CREDENTIALS_ITEM) == _problem("ghs_")
    assert _outcome(report, HOSTS_ITEM) == _problem("ghr_")
    assert _outcome(report, OTHER_HOSTS_ITEM) is None


# ---------------------------------------------------------------------------
# a check that cannot run says so, and says nothing of what it read
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("returncode", "problem"),
    [
        (FILE_STATUS, NOT_A_FILE),
        (TOOL_STATUS, NO_TOOL),
        (7, "could not be checked (the check exited 7)"),
    ],
    ids=["not a file", "a tool is missing", "any other status"],
)
def test_a_check_that_could_not_run_fails_and_says_why_for_each_file(
    pushed: tuple[Profile, FakeContainer], returncode: int, problem: str
) -> None:
    profile, container = pushed

    report = verify_profile(profile, TokenCheckAnswering(container, returncode, ""))

    assert [_outcome(report, item) for item in ITEMS] == [problem] * len(ITEMS)


class _WithToolStandingIn:
    """A container that runs the token check with the command `tool` replaced by the
    script `text`, and every other command, the collector's own `awk` among them, as
    `inner` does."""

    def __init__(self, inner: FakeContainer, tool: str, text: str) -> None:
        self.inner = inner
        self.tool = tool
        self.text = text

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        if tuple(argv)[3:4] == (TOKEN_SCRIPT_NAME,):
            with self.inner.standing_in(self.tool, self.text):
                return self.inner(argv, stdin, root=root)
        return self.inner(argv, stdin, root=root)


def _failing(status: int) -> str:
    """A tool that complains and ends with `status`, as one does that cannot run its
    program or read its input."""
    return f"#!/bin/sh\necho 'the tool failed' >&2\nexit {status}\n"


@pytest.mark.parametrize("status", [1, 2])
@pytest.mark.parametrize(
    ("tool", "problem"),
    [("awk", AWK_FAILED), ("tr", BYTES_FAILED), ("cmp", BYTES_FAILED)],
    ids=["awk", "tr", "cmp"],
)
def test_a_tool_that_fails_is_a_check_that_could_not_run_and_never_a_pass(
    pushed: tuple[Profile, FakeContainer], tool: str, problem: str, status: int
) -> None:
    profile, container = pushed
    _plant(container, "credentials", a_github_token("ghp_"))
    _plant(container, "hosts", a_github_token("ghs_"))

    report = verify_profile(
        profile, _WithToolStandingIn(container, tool, _failing(status))
    )

    assert [_outcome(report, item) for item in ITEMS] == [problem] * len(ITEMS)
    assert not [
        line for line in report.lines() if line.startswith("PASS no undeclared")
    ]


@pytest.mark.parametrize("tool", ["grep", "sed", "sort"])
def test_the_check_needs_no_tool_but_awk_tr_and_cmp(
    pushed: tuple[Profile, FakeContainer], tool: str
) -> None:
    """A pipeline is as good as its last command, so each tool that a check pipes
    through is one more way for it to say nothing and pass. A tool that fails here is
    not one the check runs."""
    profile, container = pushed
    _plant(container, "credentials", a_github_token("ghp_"))
    _plant(container, "hosts", a_github_token("ghs_"))

    report = verify_profile(profile, _WithToolStandingIn(container, tool, _failing(2)))

    assert _outcome(report, CREDENTIALS_ITEM) == _problem("ghp_")
    assert _outcome(report, HOSTS_ITEM) == _problem("ghs_")


@pytest.mark.parametrize("where", ["credentials", "hosts"])
def test_a_file_that_holds_a_nul_byte_could_not_be_checked_whole(
    pushed: tuple[Profile, FakeContainer], where: str
) -> None:
    """Some tools stop reading a line at a NUL byte and others print a note on their
    error output and nothing on the other, so a token after one could pass."""
    profile, container = pushed
    _plant(container, where, a_github_token("ghp_"))
    name = CREDENTIALS if where == "credentials" else HOSTS
    container.write(name, container.read(name) + "\x00\n")

    report = verify_profile(profile, container)

    item = CREDENTIALS_ITEM if where == "credentials" else HOSTS_ITEM
    assert _outcome(report, item) == BYTES_FAILED


def test_an_answer_that_is_not_a_list_of_known_prefixes_is_not_repeated(
    pushed: tuple[Profile, FakeContainer], caplog: pytest.LogCaptureFixture
) -> None:
    profile, container = pushed
    caplog.set_level(logging.DEBUG)
    value = a_github_token("ghs_")

    answering = TokenCheckAnswering(container, 0, f"{value}\nghz_\n")

    report = verify_profile(profile, answering)

    assert [_outcome(report, item) for item in ITEMS] == [NOT_UNDERSTOOD] * len(ITEMS)
    shown = "\n".join([*report.lines(), repr(report), caplog.text])
    assert not said_in({"the answer": value}, shown)


def test_a_credentials_path_that_is_a_folder_is_not_a_file_to_read(
    tmp_path: Path,
) -> None:
    _, values = a_mac()
    container = a_container(tmp_path, values)
    container.path(CREDENTIALS).mkdir(parents=True)

    report = verify_profile(profile_of(), container)

    assert _outcome(report, CREDENTIALS_ITEM) == NOT_A_FILE
    assert _outcome(report, HOSTS_ITEM) is None, "a missing hosts.yml holds no token"


def test_a_push_does_not_run_the_token_checks(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    """A push writes what the profile declares and checks it wrote it. A token it
    cannot remove is not that, so the checks are the verification's alone."""
    profile, _ = pushed
    checks = module("profile_checks")
    settings = module("profile_push").settings_for(profile, TEMPLATES)

    items = [check.item for check in checks.declared_checks(profile, settings)]

    assert items
    assert not [item for item in items if "undeclared token" in item]


# ---------------------------------------------------------------------------
# the shape is the scanner's, and the value stays in the container
# ---------------------------------------------------------------------------


def test_the_container_side_shape_writes_no_prefix_of_its_own() -> None:
    tokens = module("profile_tokens")
    assert tokens.__file__ is not None
    text = Path(tokens.__file__).read_text(encoding="utf-8")

    for prefix in PREFIXES:
        assert prefix not in text, f"{prefix} is written in profile_tokens.py"


def _lines_of_every_shape() -> list[str]:
    """Lines that are and are not tokens, in each spelling that the boundary before a
    prefix and the least body make a difference to."""
    lines: list[str] = []
    for prefix in PREFIXES:
        for length in (0, 19, 20, 36):
            body = a_token("", length)
            lines += [
                prefix + body,
                f"x{prefix}{body}",
                f"_{prefix}{body}",
                f"9{prefix}{body}",
                f" {prefix}{body} ",
                f"={prefix}{body}",
                f"@{prefix}{body}",
                f"-{prefix}{body}",
                f"{prefix}{body}-{body}",
                f"{prefix}{body}.",
                f'"{prefix}{body}"',
                f"{prefix}{body} {prefix}{body}",
            ]
    return lines


def _credentials_check() -> Check:
    """The check of the credentials file, for a profile whose accounts no line of the
    cases is."""
    check: Check = module("profile_tokens").token_checks(profile_of())[0]
    return check


def _prefix_of(line: str) -> str:
    """The one prefix that `line` holds."""
    (prefix,) = [prefix for prefix in PREFIXES if prefix in line]
    return prefix


def test_the_container_side_check_agrees_with_the_scanner_on_every_line(
    tmp_path: Path,
) -> None:
    detector = secrets_scan.GENERIC_DETECTORS_BY_ID["github-token"]
    check = _credentials_check()
    container = FakeContainer(tmp_path)
    disagreements: list[str] = []
    found = 0
    lines = _lines_of_every_shape()
    for line in lines:
        container.write(CREDENTIALS, line + "\n")
        match = detector.find(line)
        found += match is not None
        expected = None if match is None else _problem(_prefix_of(line))
        if check.run(container) != expected:
            disagreements.append(line[:16])

    assert found, "the cases hold no token, so they prove nothing"
    assert found != len(lines), "every case is a token"
    assert not disagreements, disagreements


@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_token_beside_a_non_ascii_letter_is_reported_here_and_not_by_the_scanner(
    tmp_path: Path, prefix: str
) -> None:
    """Python reads a letter such as an e with an accent as part of a word and a
    check in the C locale does not, so the scanner finds no token in a word that holds
    one and this check does. That is the safe side to differ on, and it is deliberate:
    a container is never called clean because a letter sits next to a token."""
    detector = secrets_scan.GENERIC_DETECTORS_BY_ID["github-token"]
    check = _credentials_check()
    container = FakeContainer(tmp_path)
    body = a_token("", 36)
    for line in (f"é{prefix}{body}", f"{prefix}{body}é"):
        container.write(CREDENTIALS, line + "\n")

        assert detector.find(line) is None, line
        assert check.run(container) == _problem(prefix), line


# ---------------------------------------------------------------------------
# what the commands print, log and run
# ---------------------------------------------------------------------------


def _plant(container: FakeContainer, where: str, token: str) -> None:
    """`token` in an entry the profile does not declare, in the credentials file or in
    `hosts.yml`."""
    if where == "credentials":
        _append(container, CREDENTIALS, f"https://old-user:{token}@github.com\n")
    else:
        container.write(
            HOSTS,
            _hosts_yml(
                {
                    "personal-user": a_token("gho_", 36),
                    "work-user": a_token("gho_", 36),
                    "stranger": token,
                },
                active="personal-user",
                active_token=a_token("gho_", 36),
            ),
        )


@pytest.mark.parametrize("where", ["credentials", "hosts"])
@pytest.mark.parametrize("prefix", PREFIXES)
def test_no_value_reaches_an_output_a_log_a_command_line_or_a_commands_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    prefix: str,
    where: str,
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, PUSH, profile_file=profile
    )
    assert code == 0, err
    token = a_github_token(prefix)
    # A body that starts with f, the first letter of a word the output prints after a
    # prefix, so that every run meets what a random body meets one time in sixteen.
    token = prefix + "f" + token[len(prefix) + 1 :]
    _plant(world.container, where, token)
    caplog.set_level(logging.DEBUG)

    verify_code, verify_out, verify_err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )
    diff_code, diff_out, diff_err = run_profile_command(
        monkeypatch, capsys, world.wire, DIFF, profile_file=profile
    )

    item = CREDENTIALS_ITEM if where == "credentials" else HOSTS_ITEM
    assert verify_code == 1
    assert f"FAIL {item}: {_problem(prefix)}" in verify_err.splitlines()
    assert diff_code == 0
    heard = "\n".join(
        [
            verify_out,
            verify_err,
            diff_out,
            diff_err,
            caplog.text,
            world.wire.argv_text(),
            world.container.argv_text(),
            world.container.output_text(),
        ]
    )
    # The report names the prefix on purpose, so the body is what must not appear. A
    # form of the whole token holds the prefix too, and `github_pat_` followed by the
    # word `found` of the output is such a form of a token whose body starts with f.
    assert not said_in({"its body": token[len(prefix) :]}, heard)


def test_the_command_says_a_push_fixes_a_token_it_reports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    run_profile_command(monkeypatch, capsys, world.wire, PUSH, profile_file=profile)
    _plant(world.container, "credentials", a_github_token("ghs_"))

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    assert (
        f"For {CREDENTIALS_ITEM}, git.accounts old-user: push the profile again, then "
        "check again:"
    ) in err.splitlines()


def test_the_command_sends_a_token_of_another_host_to_a_rebuild_and_not_to_a_push(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A push runs `gh` for `github.com` only, so the block of another host is left as
    it is and only a rebuild is sure to clear what is in it."""
    world = machines(tmp_path)
    profile = profile_on_disk(tmp_path)
    run_profile_command(monkeypatch, capsys, world.wire, PUSH, profile_file=profile)
    _plant(world.container, "hosts", a_github_token("ghs_"))
    _append(
        world.container,
        HOSTS,
        _block_of("ghe.example.invalid", account="someone", prefix="ghp_"),
    )

    code, _, err = run_profile_command(
        monkeypatch, capsys, world.wire, VERIFY, profile_file=profile
    )

    assert code == 1
    lines = err.splitlines()
    assert (
        f"For {HOSTS_ITEM}, gh.accounts stranger: push the profile again, then check "
        "again:"
    ) in lines
    assert (
        f"For {OTHER_HOSTS_ITEM}: only a rebuild applies it, then check again:"
    ) in lines


@pytest.mark.parametrize("where", ["credentials", "hosts"])
def test_a_push_removes_what_the_verification_reports(
    tmp_path: Path, where: str
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    profile = profile_of()
    push_profile(profile, container, mac)
    _plant(container, where, a_github_token("ghs_"))
    assert not verify_profile(profile, container).ok

    push_profile(profile, container, mac)

    report = verify_profile(profile, container)
    assert [_outcome(report, item) for item in ITEMS] == [None] * len(ITEMS)
    assert report.ok, report.lines()


@pytest.mark.parametrize(
    ("where", "line"),
    [("credentials", "- git.accounts old-user"), ("hosts", "- gh.accounts stranger")],
)
def test_the_diff_names_the_account_and_has_no_line_for_the_token(
    pushed: tuple[Profile, FakeContainer], where: str, line: str
) -> None:
    profile, container = pushed
    push = module("profile_push")
    _plant(container, where, a_github_token("ghs_"))

    difference = push.diff_profile(
        profile, templates_dir=TEMPLATES, container=container
    )

    assert push.diff_lines(profile.name, difference) == (line,)


def test_the_check_puts_no_value_on_its_command_line_or_in_its_answer(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    planted = a_github_token("ghs_")
    _append(container, CREDENTIALS, f"https://old-user:{planted}@github.com\n")
    before = len(container.calls)

    verify_profile(profile, container)

    ran = [
        call
        for call in container.calls[before:]
        if call.argv[3:4] == (TOKEN_SCRIPT_NAME,)
    ]
    assert len(ran) == len(ITEMS)
    assert "ghs_\n" in [call.stdout for call in ran], "the check did not see the token"
    for call in ran:
        said = " ".join(call.argv) + (call.stdin or "") + call.stdout
        assert not said_in({"its body": planted[len("ghs_") :]}, said)


# ---------------------------------------------------------------------------
# the check proves the awk of the container on known samples before it reads a file
# ---------------------------------------------------------------------------

# An awk that ends well and prints nothing is no different from one that read a clean
# file, so before it reads the file the check runs the same program over a few lines
# whose answer is known and compares what it says with that answer, exactly.
CANARY_STATUS = 35
MOST_SAMPLES = 6


def _wrong_sample(number: int | None) -> str:
    """What the check says when the awk of the container got a known sample wrong, and
    the number of the sample when there is one to say."""
    which = (
        "one of its known samples" if number is None else f"its known sample {number}"
    )
    return (
        f"could not be checked (the check exited {CANARY_STATUS}): awk gave a wrong "
        f"answer for {which}"
    )


def _the_checks() -> tuple[Any, ...]:
    checks: tuple[Any, ...] = module("profile_tokens").token_checks(profile_of())
    assert [check.item for check in checks] == list(ITEMS)
    return checks


def _known_samples(check: Any) -> Sequence[Any]:
    """The known samples of `check`, each with the `text` it is run over and the
    `prefix` it has to print (empty for none)."""
    samples: Sequence[Any] = getattr(check, "canary", ())
    assert samples, f"the check of {check.item!r} has no known sample"
    return samples


def _real_awk() -> str:
    real = shutil.which("awk")
    assert real is not None
    return real


def _awk_that_answers(drops: Sequence[tuple[str, str]]) -> str:
    """An awk that is the real one, except that for each known sample text in `drops`
    it ends well and prints the answer given with it, and nothing at all for an empty
    answer."""
    lines = [
        "#!/bin/sh",
        f"real={shlex.quote(_real_awk())}",
        "for last; do :; done",
        '[ -f "$last" ] && exec "$real" "$@"',
        "input=$(cat)",
    ]
    for text, answer in drops:
        lines += [
            f'if [ "$input" = {shlex.quote(text.rstrip(chr(10)))} ]; then',
            f"  [ -z {shlex.quote(answer)} ] || printf '%s\\n' {shlex.quote(answer)}",
            "  exit 0",
            "fi",
        ]
    lines.append('printf \'%s\\n\' "$input" | "$real" "$@"')
    return "\n".join(lines) + "\n"


def _wrong_answer_for(
    samples: Sequence[Any], number: int, answer: str
) -> tuple[str, str] | None:
    """The known sample `number` of a check and a wrong answer for it: nothing at all,
    which is wrong only for a sample that has a token to find, or a prefix that is not
    its own. None when the check has no such sample or `answer` is not wrong for it."""
    if number > len(samples):
        return None
    sample = samples[number - 1]
    if answer == "another prefix":
        return sample.text, next(p for p in PREFIXES if p != sample.prefix)
    return (sample.text, "") if sample.prefix else None


@pytest.mark.parametrize(
    "awk",
    [
        "#!/bin/sh\nexit 0\n",
        "#!/bin/sh\necho 'it never ran the program' >&2\nexit 0\n",
    ],
    ids=["says nothing", "says it on standard error"],
)
def test_an_awk_that_ends_well_and_answers_nothing_is_a_check_that_could_not_run(
    pushed: tuple[Profile, FakeContainer], awk: str
) -> None:
    profile, container = pushed
    _plant(container, "credentials", a_github_token("ghp_"))
    _plant(container, "hosts", a_github_token("ghs_"))
    _append(
        container,
        HOSTS,
        _block_of("ghe.example.invalid", account="someone", prefix="ghr_"),
    )

    report = verify_profile(profile, _WithToolStandingIn(container, "awk", awk))

    assert [_outcome(report, item) for item in ITEMS] == [_wrong_sample(1)] * len(ITEMS)
    assert not [
        line for line in report.lines() if line.startswith("PASS no undeclared")
    ]


@pytest.mark.parametrize("answer", ["nothing", "another prefix"])
@pytest.mark.parametrize("number", range(1, MOST_SAMPLES + 1))
def test_an_awk_that_gets_a_known_sample_wrong_is_named_by_the_number_of_the_sample(
    pushed: tuple[Profile, FakeContainer], number: int, answer: str
) -> None:
    """An awk that never matches one kind of line is the failure a clean file hides.
    The check names the sample, which says which kind, and never what it read."""
    profile, container = pushed
    drops: list[tuple[str, str]] = []
    expected: list[str | None] = []
    for check in _the_checks():
        drop = _wrong_answer_for(_known_samples(check), number, answer)
        if drop is not None:
            drops.append(drop)
        expected.append(None if drop is None else _wrong_sample(number))
    assert answer == "nothing" or drops, f"no check has {number} known samples"

    report = verify_profile(
        profile, _WithToolStandingIn(container, "awk", _awk_that_answers(drops))
    )

    assert [_outcome(report, item) for item in ITEMS] == expected


def test_no_check_has_more_known_samples_than_the_cases_above_try() -> None:
    sizes = [len(_known_samples(check)) for check in _the_checks()]

    assert max(sizes) == MOST_SAMPLES, sizes


def test_each_check_has_known_samples_of_several_kinds_and_a_clean_one() -> None:
    for check in _the_checks():
        prefixes = [sample.prefix for sample in _known_samples(check)]

        assert any(prefixes), f"{check.item}: no sample has a token to find"
        assert not all(prefixes), f"{check.item}: no sample is a clean one"
        assert set(prefixes) - {""} <= set(PREFIXES), prefixes
        assert len(set(prefixes) - {""}) > 1, f"{check.item}: one kind of token only"


_A_TOKEN = (
    f"(?:{'|'.join(PREFIXES)})[A-Za-z0-9_]{{{secrets_scan.GITHUB_TOKEN_LEAST_BODY},}}"
)
_ANOTHER_HOST = rf"^(?!github\.com:)\S+:\n\s+oauth_token: {_A_TOKEN}"
_NO_TOKEN = rf"(?s)\A(?!.*{_A_TOKEN})"

# The kinds of line each program tells apart, as a pattern over the text of a sample
# and whether that sample has a token to find. A program that is wrong about one kind
# only is named by the sample of that kind, so each kind needs a sample of its own.
SAMPLE_KINDS = (
    (
        CREDENTIALS_ITEM,
        "the password of an account that is not declared",
        rf"https://[^:\s@]+:{_A_TOKEN}@github\.com$",
        True,
    ),
    (
        CREDENTIALS_ITEM,
        "a token where the user name belongs",
        rf"https://{_A_TOKEN}:",
        True,
    ),
    (
        CREDENTIALS_ITEM,
        "a token in the path of a line",
        rf"@github\.com/{_A_TOKEN}",
        True,
    ),
    (
        CREDENTIALS_ITEM,
        "a declared line that ends in CR",
        rf"https://[^:\s@]+:{_A_TOKEN}@github\.com\r",
        False,
    ),
    (CREDENTIALS_ITEM, "a text with no token", _NO_TOKEN, False),
    (
        HOSTS_ITEM,
        "an account of github.com that is not declared",
        rf"users:\n\s+\S+:\n\s+oauth_token: {_A_TOKEN}",
        True,
    ),
    (
        HOSTS_ITEM,
        "the token of the host, with the user line that names its account",
        rf"^github\.com:\n\s+oauth_token: {_A_TOKEN}\n\s+user: \S+",
        True,
    ),
    (
        HOSTS_ITEM,
        "an account that is declared, at both levels",
        rf"users:\n\s+\S+:\n\s+oauth_token: {_A_TOKEN}\n\s+oauth_token: {_A_TOKEN}\n",
        False,
    ),
    (HOSTS_ITEM, "a token of another host", _ANOTHER_HOST, False),
    (HOSTS_ITEM, "lines that end in CR and LF", r"\r\n", True),
    (HOSTS_ITEM, "a text with no token", _NO_TOKEN, False),
    (OTHER_HOSTS_ITEM, "a token of another host", _ANOTHER_HOST, True),
    (
        OTHER_HOSTS_ITEM,
        "a token of github.com",
        rf"^github\.com:[\s\S]*{_A_TOKEN}",
        False,
    ),
    (OTHER_HOSTS_ITEM, "a comment and lines that end in CR and LF", r"^# .*\r\n", True),
    (OTHER_HOSTS_ITEM, "a text with no token", _NO_TOKEN, False),
)


@pytest.mark.parametrize(
    ("item", "kind", "pattern", "finds"),
    SAMPLE_KINDS,
    ids=[f"{item[-24:]}: {kind}" for item, kind, _, _ in SAMPLE_KINDS],
)
def test_the_known_samples_of_each_check_hold_each_kind_of_line_it_tells_apart(
    item: str, kind: str, pattern: str, finds: bool
) -> None:
    check = next(check for check in _the_checks() if check.item == item)

    holding = [
        sample
        for sample in _known_samples(check)
        if bool(sample.prefix) is finds and re.search(pattern, sample.text, re.M)
    ]

    assert holding, f"{item}: no known sample is {kind}"


@pytest.mark.parametrize(
    ("said", "number"),
    [
        ("2\n", 2),
        ("02\n", 2),
        ("1", 1),
        ("5\n", 5),
        ("0\n", None),
        ("99\n", None),
        ("ghp_\n", None),
        ("2\n3\n", None),
        ("", None),
    ],
)
def test_the_number_of_a_wrong_sample_is_said_only_when_the_check_has_that_sample(
    pushed: tuple[Profile, FakeContainer], said: str, number: int | None
) -> None:
    profile, container = pushed
    sizes = [len(_known_samples(check)) for check in _the_checks()]

    report = verify_profile(
        profile, TokenCheckAnswering(container, CANARY_STATUS, said)
    )

    assert [_outcome(report, item) for item in ITEMS] == [
        _wrong_sample(number if number is not None and number <= size else None)
        for size in sizes
    ]
    assert "ghp_" not in "\n".join(report.lines())


@pytest.mark.parametrize("tool", ["awk", "tr", "cmp"])
def test_a_container_that_lacks_a_tool_of_the_check_says_which_it_needs(
    pushed: tuple[Profile, FakeContainer], tmp_path: Path, tool: str
) -> None:
    """The check looks for its tools before it uses one. Without that look a missing
    `cmp` would read as a file that holds a NUL byte, and a missing `awk` as a failed
    one, and the person would be told the wrong thing."""
    profile, container = pushed
    folder = tmp_path / f"path-without-{tool}"
    folder.mkdir()
    for name in ("sh", "awk", "tr", "cmp"):
        found = shutil.which(name)
        assert found is not None, name
        if name != tool:
            (folder / name).symlink_to(found)

    report = verify_profile(profile, _WithPath(container, folder))

    assert [_outcome(report, item) for item in ITEMS] == [NO_TOOL] * len(ITEMS)


class _WithPath:
    """A container that runs the token check with the PATH `folder`, and every other
    command as `inner` does."""

    def __init__(self, inner: FakeContainer, folder: Path) -> None:
        self.inner = inner
        self.folder = folder

    def __call__(
        self, argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        if tuple(argv)[3:4] != (TOKEN_SCRIPT_NAME,):
            return self.inner(argv, stdin, root=root)
        kept = self.inner.environment
        self.inner.environment = {**kept, "PATH": str(self.folder)}
        try:
            return self.inner(argv, stdin, root=root)
        finally:
            self.inner.environment = kept


def test_the_known_samples_are_run_once_for_each_file_and_before_the_file(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    """The proof costs a few lines of input: one run of the program for each known
    sample, and then the file's own."""
    profile, container = pushed
    log = "awk-calls"
    counting = (
        f'#!/bin/sh\necho "$#" >> "$HOME/{log}"\nexec {shlex.quote(_real_awk())} "$@"\n'
    )
    expected = sum(len(_known_samples(check)) + 1 for check in _the_checks())

    report = verify_profile(profile, _WithToolStandingIn(container, "awk", counting))

    calls = container.read(log).splitlines()
    container.path(log).unlink()
    assert len(calls) == expected
    assert [_outcome(report, item) for item in ITEMS] == [None] * len(ITEMS)
