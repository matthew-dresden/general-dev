"""The name that `repo_slug` takes from origin follows the same rule as every other
reader of it.

`repo_slug` reads `remote.origin.url` and names every docker context of an instance
after the last segment of its path (`docs/devcontainer.md`, A pinned `tool_ref`). It is
a reader of origin like a build is, so a URL that starts with `-`, holds a password, a
character that is not printable ASCII, a port that is not a number, or a login before
the host of an address with no scheme, is refused by it with the message of the rule
(`tool_ref.parse_origin`), which names no part of the URL.
The segment is the last of the path of the URL, so an authority is never one: an origin
with no path is refused, where it used to give the user-info and the host as the name.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from types import ModuleType

import pytest
from gitfixtures import generated_root, init_repo, run_cli
from origin_password_cases import (
    CASES,
    MESSAGES,
    PASSWORD_REFUSAL,
    Case,
    Refusal,
    holds_no_part_of_the_user_info,
    made_for_the_run,
)
from profile_select_support import git

# `repo_slug` reads what git prints in text mode, which takes a carriage return before
# the final line feed as part of that line end, so a URL that ends in a carriage return
# reaches the rule without it. The rule holds for every other row, a carriage return
# inside the URL included. A name has no use of a trailing carriage return, and no
# credential helper reads it here.
_TRAILING_CARRIAGE_RETURN = "a carriage return"
_REFUSED = [
    case
    for case in CASES
    if case.refusal is not Refusal.NONE and case.name != _TRAILING_CARRIAGE_RETURN
]


def _repo() -> ModuleType:
    return importlib.import_module("devcontainer_config.repo")


def _checkout_with_origin(tmp_path: Path, url: str) -> Path:
    """A git repository whose `remote.origin.url` is exactly `url`, as git keeps it."""
    root = generated_root(tmp_path)
    init_repo(root)
    git(root, "config", "--", "remote.origin.url", url)
    return root


@pytest.mark.parametrize("case", _REFUSED, ids=[case.name for case in _REFUSED])
def test_repo_slug_refuses_what_the_origin_rule_refuses_and_names_no_part_of_the_url(
    tmp_path: Path, case: Case
) -> None:
    user, secret = made_for_the_run()
    root = _checkout_with_origin(tmp_path, case.url(user, secret))
    repo = _repo()

    with pytest.raises(repo.RepoError) as raised:
        repo.repo_slug(root)

    assert str(raised.value) == MESSAGES[case.refusal]
    holds_no_part_of_the_user_info(str(raised.value), user, secret)


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        ("https://github.com/owner/repo.git", "repo"),
        ("https://github.com/owner/repo", "repo"),
        ("https://{user}@github.com:8443/owner/repo.git", "repo"),
        ("https://github.com/owner/repo.git?ref=x#top", "repo"),
        ("https://[::1]:8443/owner/repo.git", "repo"),
        ("ssh://git@github.com:2222/owner/repo.git", "repo"),
        ("file:///srv/git/repo.git", "repo"),
        ("git@github.com:owner/repo.git", "repo"),
        ("git@github.com:repo.git", "repo"),
        # the path of an scp-like address is everything after its first colon
        ("git@github.com:team:repo.git", "team:repo"),
        ("github.com:owner/repo.git", "repo"),
        ("/srv/git/repo.git", "repo"),
        ("../relative/repo", "repo"),
    ],
    ids=lambda value: value,
)
def test_repo_slug_is_the_last_segment_of_the_path_of_the_url(
    tmp_path: Path, url: str, slug: str
) -> None:
    user, _ = made_for_the_run()
    root = _checkout_with_origin(tmp_path, url.format(user=user))

    assert _repo().repo_slug(root) == slug


@pytest.mark.parametrize(
    "url",
    [
        "https://{user}@github.com",
        "https://github.com",
        "https://github.com:8443",
        "https://{user}@github.com:8443?ref=x",
        "https://github.com/owner/repo.git/",
    ],
    ids=lambda value: value,
)
def test_repo_slug_refuses_an_origin_with_no_final_path_segment_and_names_no_user(
    tmp_path: Path, url: str
) -> None:
    """The authority of a URL is no part of its path, so a host is never the name of the
    repository, and the user name of a URL is never a part of any name."""
    user, secret = made_for_the_run()
    root = _checkout_with_origin(tmp_path, url.format(user=user))
    repo = _repo()

    with pytest.raises(repo.RepoError, match="no final path segment") as raised:
        repo.repo_slug(root)

    holds_no_part_of_the_user_info(str(raised.value), user, secret)


def test_a_password_in_an_origin_with_no_path_is_refused_and_is_never_the_name(
    tmp_path: Path,
) -> None:
    """The case this was found with: with no path, the whole text after the last slash
    of the scheme was the name, so the user name, the password and the host were."""
    user, secret = made_for_the_run()
    root = _checkout_with_origin(tmp_path, f"https://{user}:{secret}@github.com")
    repo = _repo()

    with pytest.raises(repo.RepoError) as raised:
        repo.repo_slug(root)

    assert str(raised.value) == PASSWORD_REFUSAL
    holds_no_part_of_the_user_info(str(raised.value), user, secret)


def test_every_name_of_a_docker_context_is_refused_with_a_password_in_origin(
    tmp_path: Path,
) -> None:
    user, secret = made_for_the_run()
    root = _checkout_with_origin(
        tmp_path, f"https://{user}:{secret}@github.com/owner/repo.git"
    )
    instances = importlib.import_module("devcontainer_config.instances")
    repo = _repo()

    with pytest.raises(repo.RepoError) as raised:
        instances.docker_context(root, "inst")

    assert str(raised.value) == PASSWORD_REFUSAL


def test_a_command_that_names_a_docker_context_exits_one_with_a_password_in_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`resolve-instance` prints the docker context of the instance, which the shell
    reads for a remote engine: with a password in origin it prints none, and says why,
    naming no part of it."""
    user, secret = made_for_the_run()
    root = _checkout_with_origin(
        tmp_path, f"https://{user}:{secret}@github.com/owner/repo.git"
    )
    (root / "remote-instances" / "inst").mkdir(parents=True)
    monkeypatch.setenv("INSTANCE", "inst")
    monkeypatch.delenv("DEFAULT_REMOTE_INSTANCE", raising=False)

    exit_code = run_cli(monkeypatch, root, ["resolve-instance"])

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "DOCKER_CONTEXT" not in captured.out
    assert PASSWORD_REFUSAL in captured.err
    holds_no_part_of_the_user_info(captured.out + captured.err, user, secret)
