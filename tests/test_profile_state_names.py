"""A name read out of a container is printed only when it is a GitHub user name.

A line of `~/.git-credentials` is `https://<user>:<password>@<host>`, and the collector
reads the user part as the name of an account. The push writes a real user name there,
but a person or another tool can leave the older form that puts a token in the user part
(`https://<token>:x-oauth-basic@github.com`), and `make profile-diff` and
`make verify-container` run exactly then: before the first push, and against a
container someone has been in. So a user part that is not a GitHub user name is never
printed. The state holds the word `(unrecognized)` in its place, and so does every
report built from the state: the diff, the verify output and the state itself. The same
holds for the name of an account in `gh`'s `hosts.yml`, which is a key there.

Only the lines for `github.com` are read. A token of another service can fit the
user-name grammar (a GitLab access token is 26 characters of letters, digits and one
hyphen), so a line for any other host is never collected, and what is not collected
cannot print.

The container is a folder and the collector is the real script (`profile_push_support`).
Every credential-shaped value is generated for the run, so no source file holds one.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from gd_kit.profile import Profile
from gd_kit.profile.fields import github_username_problem
from profile_push_support import (
    FakeContainer,
    a_container,
    a_mac,
    a_token,
    module,
    profile_of,
    push_profile,
    sentinel,
    verify_profile,
)
from profile_support import TEMPLATES

UNRECOGNIZED = "(unrecognized)"
UNDECLARED_SECTION = "git.accounts"
GH_SECTION = "gh.accounts"
GH_HOSTS = ".config/gh/hosts.yml"
GITHUB_MAX_NAME = 39


def _github_pat() -> str:
    """The shape of a fine-grained token: a prefix, 22 characters, an underscore and
    59."""
    return a_token("github_pat_", 22) + "_" + a_token("", 59)


# The shapes a token takes when it is put in the user position, and the value of each.
TOKEN_SHAPES: dict[str, Callable[[], str]] = {
    "ghp": lambda: a_token("ghp_", 36),
    "gho": lambda: a_token("gho_", 36),
    "ghu": lambda: a_token("ghu_", 36),
    "ghs": lambda: a_token("ghs_", 36),
    "ghr": lambda: a_token("ghr_", 36),
    "github_pat": _github_pat,
    "classic-hex": lambda: a_token("", 40),
}

# User parts that are not a GitHub user name for a reason other than a token's shape:
# empty, a character outside letters, digits and hyphens, a hyphen at either end or
# twice in a row, and one character more than the longest name.
NOT_A_NAME = {
    "empty": "",
    "space": "has space",
    "tab": "has\ttab",
    "dot": "dotted.name",
    "leading-hyphen": "-leading",
    "trailing-hyphen": "trailing-",
    "double-hyphen": "double--hyphen",
    "non-ascii": "na\u00efve",
    "forty-characters": "a" * (GITHUB_MAX_NAME + 1),
}

# User parts that are a GitHub user name and still print: a plain one, the longest, one
# with single hyphens, and an enterprise managed user's, which ends in an underscore and
# a code.
A_NAME = {
    "plain": "old-user",
    "longest": "a" * GITHUB_MAX_NAME,
    "hyphens": "a-b-c",
    "digits": "user42",
    "enterprise-managed": "octo-cat_acme",
}


@pytest.fixture(scope="module")
def _pushed_once(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Profile, FakeContainer]:
    """A container the fixture profile was pushed into, with a Mac's worth of values
    behind it.

    One push serves the module: each case adds a line to the credentials file or an
    account to `hosts.yml`, and the fixture below puts both files back as the push wrote
    them.
    """
    profile = profile_of()
    mac, values = a_mac()
    container = a_container(tmp_path_factory.mktemp("container"), values)
    push_profile(profile, container, mac)
    return profile, container


@pytest.fixture
def pushed(
    _pushed_once: tuple[Profile, FakeContainer],
) -> Iterator[tuple[Profile, FakeContainer]]:
    profile, container = _pushed_once
    written = {name: container.read(name) for name in (".git-credentials", GH_HOSTS)}
    yield profile, container
    for name, text in written.items():
        container.write(name, text)


def _with_credential_line(container: FakeContainer, user: str) -> str:
    """The container's credentials file with one more line for `user`, and that line's
    password."""
    password = sentinel("credential-password")
    line = f"https://{user}:{password}@github.com\n"
    container.write(".git-credentials", container.read(".git-credentials") + line)
    return password


def _diff_text(profile: Profile, container: FakeContainer) -> str:
    push = module("profile_push")
    difference = push.diff_profile(
        profile, templates_dir=TEMPLATES, container=container
    )
    return "\n".join(push.diff_lines(profile.name, difference))


def _verify_text(profile: Profile, container: FakeContainer) -> str:
    return "\n".join(verify_profile(profile, container).lines())


def _state_text(profile: Profile, container: FakeContainer) -> str:
    push = module("profile_push")
    settings = push.settings_for(profile, TEMPLATES)
    return repr(module("profile_state").collect(profile, container, settings))


@pytest.mark.parametrize("shape", sorted(TOKEN_SHAPES))
def test_a_token_in_the_user_position_is_in_no_report(
    pushed: tuple[Profile, FakeContainer], shape: str
) -> None:
    profile, container = pushed
    token = TOKEN_SHAPES[shape]()
    password = _with_credential_line(container, token)

    reports = {
        "profile-diff": _diff_text(profile, container),
        "verify-container": _verify_text(profile, container),
        "state": _state_text(profile, container),
    }

    for report, text in reports.items():
        assert token not in text, f"the {report} output holds the token"
        assert password not in text, f"the {report} output holds the password"
    assert (
        f"- {UNDECLARED_SECTION} {UNRECOGNIZED}" in reports["profile-diff"].splitlines()
    )
    assert (
        f"FAIL {UNDECLARED_SECTION} {UNRECOGNIZED}: is in the container and the "
        "profile does not declare it"
    ) in reports["verify-container"].splitlines()


@pytest.mark.parametrize("label", sorted(NOT_A_NAME))
def test_a_user_part_that_is_not_a_user_name_is_not_printed(
    pushed: tuple[Profile, FakeContainer], label: str
) -> None:
    profile, container = pushed
    user = NOT_A_NAME[label]
    password = _with_credential_line(container, user)

    diff_text = _diff_text(profile, container)
    verify_text = _verify_text(profile, container)

    assert f"- {UNDECLARED_SECTION} {UNRECOGNIZED}" in diff_text.splitlines()
    assert f"FAIL {UNDECLARED_SECTION} {UNRECOGNIZED}: " in verify_text
    for text in (diff_text, verify_text):
        assert password not in text
        if user.strip():
            assert user not in text


@pytest.mark.parametrize("label", sorted(A_NAME))
def test_a_user_name_still_prints_and_its_password_does_not(
    pushed: tuple[Profile, FakeContainer], label: str
) -> None:
    profile, container = pushed
    user = A_NAME[label]
    password = _with_credential_line(container, user)

    diff_text = _diff_text(profile, container)
    verify_text = _verify_text(profile, container)

    assert f"- {UNDECLARED_SECTION} {user}" in diff_text.splitlines()
    assert f"FAIL {UNDECLARED_SECTION} {user}: " in verify_text
    assert UNRECOGNIZED not in diff_text + verify_text
    assert password not in diff_text + verify_text


def test_every_unrecognized_user_part_is_one_entry_and_the_names_beside_it_stay(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    first = TOKEN_SHAPES["ghp"]()
    second = TOKEN_SHAPES["ghs"]()
    _with_credential_line(container, first)
    _with_credential_line(container, second)
    _with_credential_line(container, "old-user")

    state = module("profile_state").collect(
        profile, container, module("profile_push").settings_for(profile, TEMPLATES)
    )

    assert state.git_accounts == {
        "personal-user",
        "work-user",
        "old-user",
        UNRECOGNIZED,
    }
    assert first not in repr(state)
    assert second not in repr(state)


# ---------------------------------------------------------------------------
# the name of an account in hosts.yml
# ---------------------------------------------------------------------------


def _with_gh_account(container: FakeContainer, name: str) -> str:
    """The container's `hosts.yml` signed in as one more account, named `name`, and the
    token of that account."""
    token = sentinel("gh-account-token")
    block = f"    users:\n        {name}:\n            oauth_token: {token}\n"
    container.write(
        GH_HOSTS, container.read(GH_HOSTS).replace("    users:\n", block, 1)
    )
    return token


@pytest.mark.parametrize("shape", sorted(TOKEN_SHAPES))
def test_a_token_as_the_name_of_a_gh_account_is_in_no_report(
    pushed: tuple[Profile, FakeContainer], shape: str
) -> None:
    profile, container = pushed
    name = TOKEN_SHAPES[shape]()
    token = _with_gh_account(container, name)

    reports = {
        "profile-diff": _diff_text(profile, container),
        "verify-container": _verify_text(profile, container),
        "state": _state_text(profile, container),
    }

    for report, text in reports.items():
        assert name not in text, f"the {report} output holds the name"
        assert token not in text, f"the {report} output holds the account's token"
    assert f"- {GH_SECTION} {UNRECOGNIZED}" in reports["profile-diff"].splitlines()
    assert (
        f"FAIL {GH_SECTION} {UNRECOGNIZED}: is in the container and the profile does "
        "not declare it"
    ) in reports["verify-container"].splitlines()


@pytest.mark.parametrize("label", sorted(A_NAME))
def test_the_name_of_a_gh_account_that_is_a_user_name_still_prints(
    pushed: tuple[Profile, FakeContainer], label: str
) -> None:
    profile, container = pushed
    user = A_NAME[label]
    token = _with_gh_account(container, user)

    diff_text = _diff_text(profile, container)
    verify_text = _verify_text(profile, container)

    assert f"- {GH_SECTION} {user}" in diff_text.splitlines()
    assert f"FAIL {GH_SECTION} {user}: " in verify_text
    assert UNRECOGNIZED not in diff_text + verify_text
    assert token not in diff_text + verify_text


def test_every_unrecognized_gh_account_is_one_entry_and_the_names_beside_it_stay(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    first = TOKEN_SHAPES["ghp"]()
    second = TOKEN_SHAPES["ghr"]()
    for name in (first, second, "old-user"):
        _with_gh_account(container, name)

    state = module("profile_state").collect(
        profile, container, module("profile_push").settings_for(profile, TEMPLATES)
    )

    assert state.gh_accounts == {"personal-user", "work-user", "old-user", UNRECOGNIZED}
    assert first not in repr(state)
    assert second not in repr(state)


# ---------------------------------------------------------------------------
# a line for another host is not read
# ---------------------------------------------------------------------------

# The profile's accounts are GitHub accounts, so the collector reads `github.com` lines
# and no other. A token of another service can fit the user-name grammar (a GitLab
# `glpat-` token is 26 characters of letters, digits and one hyphen), and a name that
# fits the grammar is printed, so the only line that keeps such a token out of a report
# is one that is never read.
OTHER_HOSTS = {
    "gitlab": "gitlab.com",
    "an unrelated host": "git.example.invalid",
    "a host that starts with github.com": "github.com.example.invalid",
    "a host that ends with github.com": "notgithub.com",
    "a host that differs from github.com in the dot": "github-com",
}


def _other_services_token() -> str:
    """A 26-character token in the shape a GitLab access token has, generated for this
    run."""
    token = a_token("glpat-", 20)
    assert github_username_problem(token) is None, (
        "the case needs a token that fits the grammar"
    )
    return token


@pytest.mark.parametrize("host", list(OTHER_HOSTS.values()), ids=list(OTHER_HOSTS))
def test_a_token_in_a_line_for_another_host_is_in_no_output_log_or_report(
    pushed: tuple[Profile, FakeContainer], host: str
) -> None:
    profile, container = pushed
    token = _other_services_token()
    password = sentinel("other-host-password")
    line = f"https://{token}:{password}@{host}\n"
    container.write(".git-credentials", container.read(".git-credentials") + line)

    reports = {
        "profile-diff": _diff_text(profile, container),
        "verify-container": _verify_text(profile, container),
        "state": _state_text(profile, container),
        "the container's answers": container.output_text(),
    }

    for report, text in reports.items():
        assert token not in text, f"{report} holds the token"
        assert password not in text, f"{report} holds the password"
    assert UNDECLARED_SECTION not in reports["profile-diff"]
    assert UNDECLARED_SECTION not in reports["verify-container"]
    assert UNRECOGNIZED not in reports["profile-diff"] + reports["verify-container"]


def test_the_accounts_read_are_those_of_github_with_a_line_for_another_host_beside_them(
    pushed: tuple[Profile, FakeContainer],
) -> None:
    profile, container = pushed
    _with_credential_line(container, "old-user")
    container.write(
        ".git-credentials",
        container.read(".git-credentials")
        + f"https://{_other_services_token()}:{sentinel('pw')}@gitlab.com\n",
    )

    state = module("profile_state").collect(
        profile, container, module("profile_push").settings_for(profile, TEMPLATES)
    )

    assert state.git_accounts == {"personal-user", "work-user", "old-user"}


def test_a_push_removes_a_credential_line_for_another_host_that_the_diff_never_listed(
    tmp_path: Path,
) -> None:
    """The collector reads `github.com` lines only, so the diff has nothing to say of a
    line for another host, and the push writes the file whole from the profile's
    accounts, so the line is gone afterwards. The documents say both, so a person who
    keeps such a line there is told."""
    profile = profile_of()
    mac, values = a_mac()
    container = a_container(tmp_path, values)
    push_profile(profile, container, mac)
    other = f"https://some-user:{sentinel('other-host-password')}@gitlab.com\n"
    container.write(".git-credentials", container.read(".git-credentials") + other)

    listed = _diff_text(profile, container)

    assert "gitlab.com" not in listed and UNDECLARED_SECTION not in listed
    push_profile(profile, container, mac)
    assert "gitlab.com" not in container.read(".git-credentials")
    assert "@github.com" in container.read(".git-credentials"), (
        "the profile's own lines remain"
    )


@pytest.mark.parametrize("path", ["", "/org/repository"], ids=["no path", "a path"])
def test_a_github_line_is_read_with_or_without_the_path_a_helper_may_add(
    pushed: tuple[Profile, FakeContainer], path: str
) -> None:
    """`credential.useHttpPath` makes git store a line for one repository, which is
    still an account of `github.com`."""
    profile, container = pushed
    container.write(
        ".git-credentials",
        container.read(".git-credentials")
        + f"https://old-user:{sentinel('pw')}@github.com{path}\n",
    )

    diff_text = _diff_text(profile, container)

    assert f"- {UNDECLARED_SECTION} old-user" in diff_text.splitlines()
