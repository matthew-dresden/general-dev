"""The collector: what a container holds, as names, compared with what a profile declares.

`collect` runs one script in the container, sent on stdin so that the checkout's version is the one
that runs, and turns its answer into a `gd_kit.profile.state.State` of names: the secrets and the
AWS sessions in `~/.hostcreds`, the accounts in `~/.git-credentials` and `hosts.yml`, the account
each scope commits as, the managed files that exist, and the bundles and the ref that the
container's environment records. It never prints a value, so it reads the name out of
each file in the container and leaves the rest of it there. The Claude provider is the one thing it
cannot read as a name: it is found by comparing the managed settings with the render for the
profile's own provider, so a file that differs is a changed provider and no stamp is kept beside
it. The bundles are read in three states, which are different facts: a set, none (the variable is
there and empty) and not recorded (the variable is not there, as in a container built before
bundles were recorded, by any release before 2.0.0).

The container is a folder and the script is the real one (`profile_push_support`).
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Protocol

import pytest
from gd_kit.profile import Entry, Profile
from gd_kit.profile.bundles import BUNDLES_ENV, LAYOUT_ENV, LEGACY_LAYOUT, TOOL_REF_ENV
from profile_push_support import (
    FakeContainer,
    a_container,
    a_mac,
    module,
    profile_of,
    sentinel,
)
from profile_support import TEMPLATES, profile_module

_SETTINGS = "/etc/claude-code/managed-settings.json"
_LOGIN = ["gh", "auth", "login", "--with-token", "--insecure-storage", "--hostname", "github.com"]


def _expected_settings(profile: Profile) -> str:
    push = module("profile_push")
    template = push.load_provider_template(TEMPLATES, "anthropic-oauth")
    return str(push.managed_settings_text(profile, template))


def _sign_in(container: FakeContainer, token: str) -> None:
    done = container(_LOGIN, token + "\n")
    assert done.returncode == 0, done.stderr


def _names(entries: Iterable[Entry]) -> list[tuple[str, str]]:
    return [(entry.section, entry.name) for entry in entries]


def _provider_of(profile: Profile, container: FakeContainer) -> str | None:
    found: str | None = (
        module("profile_state").collect(profile, container, _expected_settings(profile)).provider
    )
    return found


def test_the_collector_prints_names_only(tmp_path: Path) -> None:
    state_module = module("profile_state")
    profile = profile_of()
    _, values = a_mac()
    container = a_container(tmp_path, values)
    planted = {
        "git": sentinel("git-in-the-credential-file"),
        "gh": values["gh-personal-user"],
        "fragment": sentinel("fragment-value"),
        "session": sentinel("session-value"),
    }
    container.write(
        ".git-credentials",
        f"https://personal-user:{planted['git']}@github.com\n"
        f"https://work-user:{planted['git']}@github.com\n",
    )
    _sign_in(container, planted["gh"])
    container.write(".hostcreds/ZAI_API_KEY.env", f"export ZAI_API_KEY='{planted['fragment']}'\n")
    container.write(
        ".hostcreds/aws-export-example-dev.env",
        f"export AWS_SESSION_TOKEN='{planted['session']}'\n",
    )
    container.path(".hostcreds").chmod(0o700)
    before = len(container.calls)

    state = state_module.collect(profile, container, _expected_settings(profile))

    assert state.secrets == {"ZAI_API_KEY"}
    assert state.aws_export == {"example-dev"}
    assert state.git_accounts == {"personal-user", "work-user"}
    assert state.gh_accounts == {"personal-user"}
    assert {".git-credentials", ".config/gh/hosts.yml"} <= state.files
    collector = container.calls[before]
    assert collector.argv[:3] == ("sh", "-s", "--"), "the script is run from stdin"
    assert collector.stdin == state_module.COLLECT_SCRIPT
    seen = "\n".join(
        [repr(state), *(call.stdout for call in container.calls[before:]), container.argv_text()]
    )
    for value in planted.values():
        assert value not in seen
    later = [" ".join(call.argv) for call in container.calls[before + 1 :]]
    for secret_file in (".git-credentials", "hosts.yml", ".hostcreds"):
        assert not [argv for argv in later if secret_file in argv], (
            f"{secret_file} is read in the container and never sent out"
        )


def test_diff_of_collected_against_desired_reports_added_changed_removed(tmp_path: Path) -> None:
    push = module("profile_push")
    profile = profile_of()
    _, values = a_mac()
    # A container built by an earlier release holds the two provider variables, which no section of
    # a profile names any more: the diff never mentions them.
    container = a_container(
        tmp_path, values, environment={"ZAI_ENABLED": "0", "OPENROUTER_ENABLED": "0"}
    )
    stale = profile_of(
        (
            ("github", "accounts"),
            {
                "personal-user": {"name": "Personal User", "email": "personal-user@example.com"},
                "old-user": {"name": "Old User", "email": "old-user@example.com"},
            },
        ),
        (("github", "orgs"), {"example-org": "personal-user", "old-org": "old-user"}),
    )
    for relative, text in profile_module().render_identity(stale).items():
        container.write(relative, text)
    container.write(".hostcreds/OLD_SECRET.env", "export OLD_SECRET='x'\n")
    container.write(
        ".git-credentials",
        "https://personal-user:one@github.com\nhttps://old-user:two@github.com\n",
    )
    _sign_in(container, values["gh-personal-user"])
    container.write(_SETTINGS, '{"differs": true}\n', mode=0o644)

    found = push.diff_profile(profile, templates_dir=TEMPLATES, container=container)

    assert _names(found.added) == [
        ("aws.export", "example-dev"),
        ("files", ".aws/config"),
        ("files", ".config/git/config"),
        ("files", ".config/git/identity-work-user"),
        ("gh.accounts", "work-user"),
        ("git.accounts", "work-user"),
        ("secrets", "EXAMPLE_API_TOKEN"),
        ("secrets", "ZAI_API_KEY"),
    ]
    assert _names(found.changed) == [("claude", "provider"), ("identity", "example-org")]
    assert _names(found.removed) == [
        ("files", ".config/git/identity-old-user"),
        ("files", ".config/git/identity-personal-user"),
        ("git.accounts", "old-user"),
        ("identity", "old-org"),
        ("secrets", "OLD_SECRET"),
    ]
    assert not found.is_empty


def test_provider_is_changed_when_the_managed_settings_differ_from_the_render(
    tmp_path: Path,
) -> None:
    state_module = module("profile_state")
    push = module("profile_push")
    profile = profile_of()
    _, values = a_mac()
    container = a_container(tmp_path, values)

    assert _provider_of(profile, container) is None, "no managed settings, no provider"
    absent = push.diff_profile(profile, templates_dir=TEMPLATES, container=container)
    assert ("claude", "provider") in _names(absent.added)

    container.write(_SETTINGS, _expected_settings(profile), mode=0o644)
    assert _provider_of(profile, container) == profile.claude.provider
    matched = push.diff_profile(profile, templates_dir=TEMPLATES, container=container)
    assert [
        entry for entry in (*matched.changed, *matched.added) if entry.section == "claude"
    ] == []

    container.write(_SETTINGS, _expected_settings(profile) + " ", mode=0o644)
    assert _provider_of(profile, container) == state_module.DIFFERS
    changed = push.diff_profile(profile, templates_dir=TEMPLATES, container=container)
    assert _names(changed.changed) == [("claude", "provider")]

    other = profile_of((("claude",), {"provider": "zai"}))
    other_template = push.load_provider_template(TEMPLATES, "zai")
    container.write(_SETTINGS, push.managed_settings_text(other, other_template), mode=0o644)
    assert _provider_of(profile, container) == state_module.DIFFERS, (
        "only the render for the profile's own provider is compared, and no stamp is read"
    )
    assert not [path for path in container.home.rglob("*") if "stamp" in path.name]


def test_the_default_identity_is_the_account_whose_user_section_the_file_starts_with(
    tmp_path: Path,
) -> None:
    state_module = module("profile_state")
    profile = profile_of()
    _, values = a_mac()
    container = a_container(tmp_path, values)
    swapped = profile_of((("github", "default"), "work-user"))
    for relative, text in profile_module().render_identity(swapped).items():
        container.write(relative, text)

    state = state_module.collect(profile, container, _expected_settings(profile))

    assert dict(state.identity) == {"(default)": "work-user", "example-org": "work-user"}


def test_an_identity_file_the_profile_does_not_recognize_has_a_default_that_differs(
    tmp_path: Path,
) -> None:
    state_module = module("profile_state")
    profile = profile_of()
    _, values = a_mac()
    container = a_container(tmp_path, values)
    container.write(
        ".config/git/profile-identity", "[user]\n\tname = Nobody\n\temail = x@example.com\n"
    )

    state = state_module.collect(profile, container, _expected_settings(profile))

    assert dict(state.identity) == {"(default)": state_module.DIFFERS}


def test_hosts_yml_is_read_whatever_its_indentation_and_only_for_github_com(
    tmp_path: Path,
) -> None:
    state_module = module("profile_state")
    profile = profile_of()
    _, values = a_mac()
    container = a_container(tmp_path, values)
    container.write(
        ".config/gh/hosts.yml",
        "ghe.example.com:\n  users:\n    elsewhere:\n  user: elsewhere\n"
        "github.com:\n  git_protocol: https\n  users:\n    personal-user:\n"
        "      oauth_token: not-printed\n    work-user:\n  user: personal-user\n",
    )

    state = state_module.collect(profile, container, _expected_settings(profile))

    assert state.gh_accounts == {"personal-user", "work-user"}
    assert "not-printed" not in container.output_text()


class _Recorded(Protocol):
    """The part of a collected `State` that says what the container was built with."""

    @property
    def bundles(self) -> frozenset[str] | None: ...

    @property
    def tool(self) -> Mapping[str, str]: ...

    @property
    def legacy_layout(self) -> bool: ...


def _collected(profile: Profile, container: FakeContainer) -> _Recorded:
    state: _Recorded = module("profile_state").collect(
        profile, container, _expected_settings(profile)
    )
    return state


@pytest.mark.parametrize(
    ("built_with", "expected"),
    [
        pytest.param(("aws", "terraform"), frozenset({"aws", "terraform"}), id="a set"),
        pytest.param((), frozenset(), id="none: the variable is there and empty"),
        pytest.param(None, None, id="not recorded: the variable is not there"),
    ],
)
def test_the_bundles_are_read_back_in_three_states_a_set_none_and_not_recorded(
    tmp_path: Path, built_with: tuple[str, ...] | None, expected: frozenset[str] | None
) -> None:
    _, values = a_mac()
    container = a_container(tmp_path, values, bundles=built_with)

    state = _collected(profile_of(), container)

    assert state.bundles == expected
    assert (state.bundles is None) is (expected is None)


def test_the_collector_asks_for_the_three_variables_by_the_names_the_override_writes(
    tmp_path: Path,
) -> None:
    """The names are spelled once, in gd-kit, so the override that writes them and the collector
    that reads them cannot drift apart."""
    _, values = a_mac()
    container = a_container(tmp_path, values)

    _collected(profile_of(), container)

    collector = next(call for call in container.calls if call.argv[:3] == ("sh", "-s", "--"))
    assert BUNDLES_ENV in collector.argv
    assert TOOL_REF_ENV in collector.argv
    assert LAYOUT_ENV in collector.argv


@pytest.mark.parametrize(
    ("built_with", "tool_ref", "expected"),
    [
        pytest.param(
            ("aws",), "devcontainer--v2.0.0", {"ref": "devcontainer--v2.0.0"}, id="pinned"
        ),
        pytest.param(("aws",), "", {}, id="recorded as unpinned: present and empty"),
        pytest.param(None, "", {}, id="built before the record: the variable is not there"),
    ],
)
def test_the_ref_is_read_back_and_unpinned_is_an_empty_section(
    tmp_path: Path, built_with: tuple[str, ...] | None, tool_ref: str, expected: dict[str, str]
) -> None:
    _, values = a_mac()
    container = a_container(tmp_path, values, bundles=built_with, tool_ref=tool_ref)

    state = _collected(profile_of(), container)

    assert dict(state.tool) == expected


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        pytest.param(LEGACY_LAYOUT, True, id="the layout from before bundles"),
        pytest.param(None, False, id="no record: the variable is not there"),
        pytest.param("", False, id="an empty record"),
        pytest.param("bundles", False, id="a value that is not the name of that layout"),
    ],
)
def test_the_layout_a_container_records_is_read_back_and_only_that_name_of_it_counts(
    tmp_path: Path, record: str | None, expected: bool
) -> None:
    _, values = a_mac()
    container = a_container(
        tmp_path, values, environment={} if record is None else {LAYOUT_ENV: record}
    )

    state = _collected(profile_of(), container)

    assert state.legacy_layout is expected


def test_the_collector_is_given_four_words_and_reads_only_the_two_records_of_a_build(
    tmp_path: Path,
) -> None:
    """The managed settings path, the prefix of the AWS exports and the two variable names. The
    answer of its script has no line for anything else the container's environment holds."""
    _, values = a_mac()
    container = a_container(tmp_path, values)

    _collected(profile_of(), container)

    collector = next(call for call in container.calls if call.argv[:3] == ("sh", "-s", "--"))
    assert len(collector.argv[3:]) == 4, f"the collector takes four words: {collector.argv[3:]}"
    assert collector.argv[-2:] == (BUNDLES_ENV, TOOL_REF_ENV)
    assert (collector.stdin or "").count("printenv") == 2


def test_a_bundle_name_the_vocabulary_does_not_know_is_not_printed(tmp_path: Path) -> None:
    """The record is read out of the container like every name, so a name that is no bundle is
    held as `(unrecognized)`: what a state holds can be printed, and a value there may be a
    token."""
    _, values = a_mac()
    container = a_container(tmp_path, values)
    odd = sentinel("not-a-bundle")
    container.environment = {**container.environment, BUNDLES_ENV: f"aws,{odd},"}

    state = _collected(profile_of(), container)

    assert state.bundles == frozenset({"aws", "(unrecognized)"})
    assert odd not in repr(state)


def test_a_record_that_cannot_be_carried_on_one_line_is_an_error(tmp_path: Path) -> None:
    _, values = a_mac()
    container = a_container(tmp_path, values)
    container.environment = {**container.environment, TOOL_REF_ENV: "one\ntwo"}

    with pytest.raises(module("profile_state").CollectError, match="not a name"):
        _collected(profile_of(), container)


@pytest.mark.parametrize("record", [TOOL_REF_ENV, LAYOUT_ENV, BUNDLES_ENV])
def test_a_record_with_a_character_that_does_not_print_is_an_error(
    tmp_path: Path, record: str
) -> None:
    """The record is read out of the container's environment, which is not trusted, and it is later
    printed, so a control sequence in it is refused and never carried. The line is one line, with a
    known kind, so only the check that every character prints can refuse it."""
    _, values = a_mac()
    container = a_container(tmp_path, values)
    container.environment = {**container.environment, record: "x\x1b[31m"}

    with pytest.raises(module("profile_state").CollectError, match="not a name"):
        _collected(profile_of(), container)


def test_a_file_name_with_a_character_that_does_not_print_is_an_error(tmp_path: Path) -> None:
    """The name is on one line and has a known kind, so only the check that every character prints
    can refuse it."""
    _, values = a_mac()
    container = a_container(tmp_path, values)
    container.write(".hostcreds/x\x1b[31m.env", "x")

    with pytest.raises(module("profile_state").CollectError, match="not a name"):
        _collected(profile_of(), container)


def test_a_collector_that_fails_in_the_container_is_an_error_naming_what_it_said() -> None:
    state_module = module("profile_state")

    def failing(
        argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(list(argv), 3, "", "sh: not found\n")

    profile = profile_of()
    with pytest.raises(state_module.CollectError, match="sh: not found"):
        state_module.collect(profile, failing, _expected_settings(profile))


def test_a_name_the_collector_cannot_carry_on_one_line_is_an_error(tmp_path: Path) -> None:
    state_module = module("profile_state")
    profile = profile_of()
    _, values = a_mac()
    container = a_container(tmp_path, values)
    container.write(".hostcreds/odd\nname.env", "x")

    with pytest.raises(state_module.CollectError, match="not a name"):
        state_module.collect(profile, container, _expected_settings(profile))


def test_a_docker_exec_names_the_user_and_always_gives_the_command_a_stdin() -> None:
    state_module = module("profile_state")
    seen: list[tuple[list[str], str | None]] = []

    def run(argv: Sequence[str], stdin: str | None) -> subprocess.CompletedProcess[str]:
        seen.append((list(argv), stdin))
        return subprocess.CompletedProcess(list(argv), 0, "", "")

    execute = state_module.DockerExec(("docker", "--context", "engine"), "the-id", "vscode", run)
    execute(["sh", "-s"], "script")
    execute(["true"], root=True)
    execute(["cat"])

    prefix = ["docker", "--context", "engine", "exec", "-i", "-u"]
    assert seen == [
        ([*prefix, "vscode", "the-id", "sh", "-s"], "script"),
        ([*prefix, "root", "the-id", "true"], ""),
        ([*prefix, "vscode", "the-id", "cat"], ""),
    ]


def test_an_identity_file_that_cannot_be_read_is_an_error_naming_it(tmp_path: Path) -> None:
    state_module = module("profile_state")
    profile = profile_of()
    _, values = a_mac()
    container = a_container(tmp_path, values)
    container.path(".config/git/profile-identity").mkdir(parents=True)

    with pytest.raises(state_module.CollectError, match="reading .config/git/profile-identity"):
        state_module.collect(profile, container, _expected_settings(profile))


def test_a_comparison_that_cannot_run_is_an_error_naming_what_it_said(tmp_path: Path) -> None:
    state_module = module("profile_state")
    profile = profile_of()
    _, values = a_mac()
    inner = a_container(tmp_path, values)
    inner.write(_SETTINGS, _expected_settings(profile), mode=0o644)

    def broken_cmp(
        argv: Sequence[str], stdin: str | None = None, *, root: bool = False
    ) -> subprocess.CompletedProcess[str]:
        if argv[0] == "cmp":
            return subprocess.CompletedProcess(list(argv), 2, "", "cmp: Input/output error\n")
        return inner(argv, stdin, root=root)

    with pytest.raises(state_module.CollectError, match="Input/output error"):
        state_module.collect(profile, broken_cmp, _expected_settings(profile))
