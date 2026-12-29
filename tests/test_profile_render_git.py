"""The git renderers: credential config, identity files and the include stanza.

Three files come out of a profile's `github` section, and all of them are text. The
credential config is `~/.config/git/config`: the `store` helper and a username rule for
the host and for each organization, which the profile push writes into the container.
The identity is a file, `~/.config/git/profile-identity`, holding the default account's
`[user]` and two `includeIf` blocks per organization, each pointing at one identity file
per account. One more piece of text puts that identity where it wins: an `[include]`
that is the last thing in `~/.gitconfig`. Git reads `~/.gitconfig` after
`~/.config/git/config`, and the last value it reads wins, so only an include written
last beats the `user.*` that `~/.gitconfig` may hold itself.

The cases that read the text run the real `git` over it, because what matters is what
git decides, not what the text looks like. The renderers are pure: they read nothing and
write nothing.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from devcontainer_config.hostprobe import read_positive_seconds
from gd_kit.executables import resolve_executable
from profile_support import changed, fixture_document, golden, load, profile_module

# The variable and the default bounding every process this suite starts.
_TIMEOUT_ENV_VAR = "PROFILE_RENDER_GIT_TEST_TIMEOUT_SECONDS"
_DEFAULT_TIMEOUT_SECONDS = 60.0

# `hasconfig:remote.*.url:` needs git 2.36, which every supported runner and the
# devcontainer have.


def _profile(*edits: tuple[tuple[str, ...], object]) -> Any:
    return profile_module().parse_profile(
        changed(fixture_document(), *edits), name="demo"
    )


def _git_env(home: Path) -> dict[str, str]:
    """An environment in which git reads `home` and nothing else: no system or injected
    config."""
    return {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_NOSYSTEM": "1"}


def _git(home: Path, *args: str, cwd: Path | None = None) -> str:
    done = subprocess.run(
        [resolve_executable("git"), *args],
        cwd=cwd or home,
        env=_git_env(home),
        capture_output=True,
        text=True,
        check=False,
        timeout=read_positive_seconds(_TIMEOUT_ENV_VAR, _DEFAULT_TIMEOUT_SECONDS),
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _config_value(home: Path, file: Path, key: str) -> str:
    return _git(home, "config", "--file", str(file), "--get", key).rstrip("\n")


# ---------------------------------------------------------------------------
# the credential config
# ---------------------------------------------------------------------------


def test_the_credential_config_is_the_store_helper_and_one_rule_per_route() -> None:
    text = profile_module().render_credential_config(_profile())

    assert text == golden("git-credential-config")


def test_the_host_rule_comes_first_and_the_organizations_follow_in_name_order() -> None:
    orgs = {
        "zeta-org": "work-user",
        "alpha-org": "personal-user",
        "mid-org": "work-user",
    }

    text = profile_module().render_credential_config(
        _profile((("github", "orgs"), orgs))
    )

    urls = [line for line in text.splitlines() if line.startswith('[credential "')]
    assert urls == [
        '[credential "https://github.com"]',
        *(f'[credential "https://github.com/{org}"]' for org in sorted(orgs)),
    ]


def test_a_profile_without_orgs_has_only_the_host_rule() -> None:
    text = profile_module().render_credential_config(_profile((("github", "orgs"), {})))

    assert text.count('[credential "') == 1
    assert "helper = store" in text


def test_the_credential_config_is_a_config_file_git_can_read(tmp_path: Path) -> None:
    file = tmp_path / "config"
    file.write_text(
        profile_module().render_credential_config(_profile()), encoding="utf-8"
    )

    listed = _git(tmp_path, "config", "--file", str(file), "--list").splitlines()

    assert "credential.helper=store" in listed
    assert "credential.https://github.com.username=personal-user" in listed
    assert "credential.https://github.com/example-org.username=work-user" in listed


# ---------------------------------------------------------------------------
# the identity files
# ---------------------------------------------------------------------------


def test_the_identity_files_are_the_default_and_one_file_per_routed_account() -> None:
    files = profile_module().render_identity(_profile())

    assert files == {
        ".config/git/profile-identity": golden("git-profile-identity"),
        ".config/git/identity-work-user": golden("git-identity-work-user"),
    }


def test_the_paths_are_relative_to_home() -> None:
    files = profile_module().render_identity(_profile())

    assert all(not path.startswith("/") for path in files)


def test_each_org_has_https_and_ssh_blocks_as_hasconfig_reads_urls_as_written() -> None:
    text = profile_module().render_identity(_profile())[".config/git/profile-identity"]

    assert "hasconfig:remote.*.url:https://github.com/example-org/**" in text
    assert "hasconfig:remote.*.url:git@github.com:example-org/**" in text
    assert text.count("[includeIf") == 2


def test_two_orgs_that_route_to_one_account_share_one_identity_file() -> None:
    orgs = {"alpha-org": "work-user", "beta-org": "work-user"}

    files = profile_module().render_identity(_profile((("github", "orgs"), orgs)))

    assert sorted(files) == [
        ".config/git/identity-work-user",
        ".config/git/profile-identity",
    ]
    assert files[".config/git/profile-identity"].count("[includeIf") == 4


def test_an_org_that_routes_to_the_default_account_still_points_at_a_file_for_it() -> (
    None
):
    orgs = {"alpha-org": "personal-user"}

    files = profile_module().render_identity(_profile((("github", "orgs"), orgs)))

    assert ".config/git/identity-personal-user" in files
    assert ".config/git/identity-work-user" not in files


def test_without_orgs_there_is_only_the_default_identity() -> None:
    files = profile_module().render_identity(_profile((("github", "orgs"), {})))

    assert list(files) == [".config/git/profile-identity"]
    assert "[includeIf" not in files[".config/git/profile-identity"]


def test_the_organizations_are_written_in_name_order() -> None:
    orgs = {"zeta-org": "work-user", "alpha-org": "personal-user"}

    text = profile_module().render_identity(_profile((("github", "orgs"), orgs)))[
        ".config/git/profile-identity"
    ]

    assert text.index("alpha-org") < text.index("zeta-org")


@pytest.mark.parametrize(
    "name",
    [
        'Jane "JD" Doe',
        "O'Brien",
        "A#B",
        "C;D",
        "back\\slash",
        "Zoë Ünï",
        "A  B",
        "x # y",
    ],
)
def test_a_display_name_with_punctuation_reads_back_from_git_unchanged(
    tmp_path: Path, name: str
) -> None:
    profile = _profile((("github", "accounts", "personal-user", "name"), name))
    files = profile_module().render_identity(profile)
    identity = tmp_path / "identity"
    identity.write_text(files[".config/git/profile-identity"], encoding="utf-8")

    assert _config_value(tmp_path, identity, "user.name") == name


# ---------------------------------------------------------------------------
# the include stanza
# ---------------------------------------------------------------------------


def test_the_stanza_is_the_exact_marker_delimited_include() -> None:
    module = profile_module()

    assert module.IDENTITY_STANZA == golden("git-include-stanza")
    lines = module.IDENTITY_STANZA.splitlines()
    assert lines[0] == module.IDENTITY_BEGIN_MARKER
    assert lines[-1] == module.IDENTITY_END_MARKER
    assert module.IDENTITY_STANZA.endswith("\n")


def test_the_stanza_includes_the_identity_file_by_a_home_relative_path() -> None:
    module = profile_module()

    assert f"path = ~/{module.IDENTITY_PATH}" in module.IDENTITY_STANZA
    assert module.IDENTITY_PATH in module.render_identity(_profile())


_USER_CONFIG = (
    "[user]\n\tname = Mac User\n\temail = mac@example.com\n[core]\n\teditor = vi\n"
)


def _stanza() -> str:
    return str(profile_module().IDENTITY_STANZA)


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        pytest.param("", "{stanza}", id="empty"),
        pytest.param("  \n\n", "{stanza}", id="whitespace-only"),
        pytest.param(
            _USER_CONFIG, _USER_CONFIG + "\n{stanza}", id="a-config-with-user-and-more"
        ),
        pytest.param(
            _USER_CONFIG.rstrip("\n"),
            _USER_CONFIG + "\n{stanza}",
            id="no-final-newline",
        ),
        pytest.param(
            _USER_CONFIG + "\n\n\n", _USER_CONFIG + "\n{stanza}", id="trailing-blanks"
        ),
        pytest.param(
            _USER_CONFIG + "\n{stanza}", _USER_CONFIG + "\n{stanza}", id="already-last"
        ),
        pytest.param(
            "{stanza}\n" + _USER_CONFIG,
            "\n" + _USER_CONFIG + "\n{stanza}",
            id="in-front-moves-to-the-end",
        ),
        pytest.param(
            "[a]\n\tx = 1\n{stanza}[b]\n\ty = 2\n",
            "[a]\n\tx = 1\n[b]\n\ty = 2\n\n{stanza}",
            id="in-the-middle-moves-to-the-end",
        ),
        pytest.param(
            "{stanza}" + _USER_CONFIG + "{stanza}",
            _USER_CONFIG + "\n{stanza}",
            id="twice-becomes-once",
        ),
        pytest.param(
            "[user]\r\n\tname = Mac User\r\n",
            "[user]\r\n\tname = Mac User\r\n\n{stanza}",
            id="crlf-lines-are-kept",
        ),
    ],
)
def test_the_stanza_ends_up_exactly_once_at_the_very_end(
    current: str, expected: str
) -> None:
    module = profile_module()
    stanza = module.IDENTITY_STANZA

    result = module.ensure_identity_include(current.replace("{stanza}", stanza))

    assert result == expected.replace("{stanza}", stanza)
    assert result.count(module.IDENTITY_BEGIN_MARKER) == 1
    assert result.count(module.IDENTITY_END_MARKER) == 1
    assert result.endswith(stanza)


@pytest.mark.parametrize(
    "current", ["", _USER_CONFIG, "{stanza}" + _USER_CONFIG, "[a]\n"]
)
def test_ensuring_twice_changes_nothing_the_second_time(current: str) -> None:
    module = profile_module()
    once = module.ensure_identity_include(
        current.replace("{stanza}", module.IDENTITY_STANZA)
    )

    assert module.ensure_identity_include(once) == once


def test_a_config_that_is_already_right_is_returned_equal_so_a_caller_can_compare() -> (
    None
):
    module = profile_module()
    right = module.ensure_identity_include(_USER_CONFIG)

    assert module.ensure_identity_include(right) == right
    assert module.ensure_identity_include(_USER_CONFIG) != _USER_CONFIG


def test_the_settings_around_the_stanza_are_kept_in_order() -> None:
    module = profile_module()
    current = f"[a]\n\tx = 1\n{module.IDENTITY_STANZA}[b]\n\ty = 2\n"

    result = module.ensure_identity_include(current)

    assert (
        result.index("[a]")
        < result.index("[b]")
        < result.index(module.IDENTITY_BEGIN_MARKER)
    )


@pytest.mark.parametrize(
    "current",
    [
        pytest.param("[a]\n{begin}\n[include]\n", id="begin-without-end"),
        pytest.param("[a]\n{end}\n", id="end-without-begin"),
        pytest.param("{end}\n{begin}\n", id="end-before-begin"),
        pytest.param("{begin}\n{begin}\n{end}\n", id="begin-inside-a-block"),
        pytest.param("{begin}\n{end}\n{end}\n", id="a-second-end"),
    ],
)
def test_a_half_written_stanza_is_refused_rather_than_guessed_at(current: str) -> None:
    module = profile_module()
    text = current.format(
        begin=module.IDENTITY_BEGIN_MARKER, end=module.IDENTITY_END_MARKER
    )

    with pytest.raises(module.GitConfigError) as raised:
        module.ensure_identity_include(text)

    assert "marker" in str(raised.value)
    assert module.IDENTITY_BEGIN_MARKER in str(raised.value)


# ---------------------------------------------------------------------------
# what git decides
# ---------------------------------------------------------------------------


def _install(home: Path, profile: Any, gitconfig: str) -> None:
    module = profile_module()
    for relative, text in module.render_identity(profile).items():
        target = home / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    (home / ".gitconfig").write_text(
        module.ensure_identity_include(gitconfig), encoding="utf-8"
    )


def _repository(home: Path, name: str, remote: str | None) -> Path:
    repository = home / "work" / name
    repository.mkdir(parents=True)
    _git(home, "init", "--quiet", cwd=repository)
    if remote is not None:
        _git(home, "remote", "add", "origin", remote, cwd=repository)
    return repository


def _identity(home: Path, repository: Path) -> str:
    return _git(home, "var", "GIT_AUTHOR_IDENT", cwd=repository).rsplit(" ", 2)[0]


def _who(profile: Any, username: str) -> str:
    account = profile.github.account(username)
    return f"{account.name} <{account.email}>"


@pytest.mark.parametrize(
    ("remote", "expected"),
    [
        pytest.param(
            "https://github.com/example-org/tool.git", "work-user", id="https"
        ),
        pytest.param("git@github.com:example-org/tool.git", "work-user", id="ssh"),
        pytest.param(
            "https://github.com/another-org/tool.git", "personal-user", id="other-org"
        ),
        pytest.param(
            "git@github.com:another-org/tool.git", "personal-user", id="other-org-ssh"
        ),
        pytest.param(
            "https://example.com/example-org/tool.git", "personal-user", id="other-host"
        ),
        pytest.param(None, "personal-user", id="no-remote"),
    ],
)
def test_the_identity_git_uses_follows_the_remote_and_beats_the_machines_own_user(
    tmp_path: Path, remote: str | None, expected: str
) -> None:
    profile = _profile()
    _install(tmp_path, profile, _USER_CONFIG)
    repository = _repository(tmp_path, "tool", remote)

    assert _identity(tmp_path, repository) == _who(profile, expected)


def test_an_include_that_is_not_last_loses_to_the_users_own_settings(
    tmp_path: Path,
) -> None:
    """Why the stanza is written last: git keeps the last value it reads."""
    module = profile_module()
    profile = _profile()
    for relative, text in module.render_identity(profile).items():
        (tmp_path / relative).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / relative).write_text(text, encoding="utf-8")
    (tmp_path / ".gitconfig").write_text(
        module.IDENTITY_STANZA + _USER_CONFIG, encoding="utf-8"
    )
    repository = _repository(tmp_path, "tool", None)

    assert _identity(tmp_path, repository) == "Mac User <mac@example.com>"


def test_a_user_who_set_no_identity_of_their_own_gets_the_profiles(
    tmp_path: Path,
) -> None:
    profile = _profile()
    _install(tmp_path, profile, "")
    repository = _repository(tmp_path, "tool", "git@github.com:example-org/tool.git")

    assert _identity(tmp_path, repository) == _who(profile, "work-user")


def test_the_credential_config_and_the_identity_work_together(tmp_path: Path) -> None:
    module = profile_module()
    profile = _profile()
    _install(tmp_path, profile, _USER_CONFIG)
    credentials = tmp_path / ".config" / "git" / "config"
    credentials.write_text(module.render_credential_config(profile), encoding="utf-8")
    repository = _repository(
        tmp_path, "tool", "https://github.com/example-org/tool.git"
    )

    assert _identity(tmp_path, repository) == _who(profile, "work-user")
    assert (
        _git(
            tmp_path,
            "config",
            "--get",
            "credential.https://github.com/example-org.username",
            cwd=repository,
        ).strip()
        == "work-user"
    )


# ---------------------------------------------------------------------------
# the renderers are pure and deterministic
# ---------------------------------------------------------------------------


def test_rendering_twice_gives_the_same_bytes() -> None:
    module = profile_module()
    profile = _profile()

    assert module.render_credential_config(profile) == module.render_credential_config(
        profile
    )
    assert module.render_identity(profile) == module.render_identity(profile)


def test_a_profile_loaded_from_disk_renders_as_one_parsed_in_memory(
    tmp_path: Path,
) -> None:
    module = profile_module()

    assert module.render_identity(
        load(tmp_path, fixture_document())
    ) == module.render_identity(_profile())
