"""The files a profile push writes into a container, with the mode each has to have.

The secrets of a profile become one fragment each in `~/.hostcreds`, a directory of mode 700 with
files of mode 600, and each AWS session the profile exports becomes one more fragment with the
expiry guard. `~/.aws/config` is the text `render_aws_config` returns. The managed settings are
`/etc/claude-code/managed-settings.json` of mode 644 in a directory of mode 755, written under an
explicit umask, so a zero umask in the exec does not widen them. A secret the profile stops
declaring loses its fragment and the others stay. An opencode toggle is read from the container's
environment and is never written: a push reports one that differs as needing a rebuild.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from gd_kit.profile import Entry
from profile_push_support import (
    Edit,
    a_container,
    a_mac,
    module,
    profile_of,
    push_profile,
    recorded,
    verify_profile,
)
from profile_support import golden, profile_module

_STORE = ".hostcreds"
_NO_AWS: Edit = (("aws",), {"profiles": {}, "export": []})


def test_secret_fragments_are_600_in_a_700_directory_a_dropped_secret_is_deleted_others_stay(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)

    push_profile(profile_of(), container, mac)

    assert container.mode(_STORE) == 0o700
    names = sorted(entry.name for entry in container.path(_STORE).iterdir())
    assert names == ["EXAMPLE_API_TOKEN.env", "ZAI_API_KEY.env", "aws-export-example-dev.env"]
    assert {container.mode(f"{_STORE}/{name}") for name in names} == {0o600}
    assert f"export ZAI_API_KEY='{values['keychain-zai']}'" in container.read(
        f"{_STORE}/ZAI_API_KEY.env"
    )
    session = container.read(f"{_STORE}/aws-export-example-dev.env")
    assert f"export AWS_ACCESS_KEY_ID='{values['aws-key']}'" in session
    assert f"export AWS_SESSION_TOKEN='{values['aws-session']}'" in session
    assert 'if [ "$(date +%s)" -lt' in session, "the session carries the expiry guard"
    for key in ("keychain-token", "keychain-zai", "aws-key", "aws-secret", "aws-session"):
        holders = container.stdin_holding(values[key])
        assert len(holders) == 1 and holders[0].argv[-4].startswith(_STORE), key
    assert values["keychain-zai"] not in container.argv_text() + mac.argv_text()
    sourced = container(["sh", "-c", f'. "$HOME/{_STORE}/ZAI_API_KEY.env"; printenv ZAI_API_KEY'])
    assert sourced.stdout == values["keychain-zai"] + "\n", "the fragment exports the value"

    kept = profile_of(
        (("secrets",), {"EXAMPLE_API_TOKEN": {"source": "keychain"}}),
        (("opencode", "providers"), []),
        _NO_AWS,
    )
    container.environment = {"ZAI_ENABLED": "0", "OPENROUTER_ENABLED": "0", **recorded()}
    report = push_profile(kept, container, mac)

    assert sorted(entry.name for entry in container.path(_STORE).iterdir()) == [
        "EXAMPLE_API_TOKEN.env"
    ]
    assert container.mode(f"{_STORE}/EXAMPLE_API_TOKEN.env") == 0o600
    assert set(report.removed) >= {"secret ZAI_API_KEY", "aws export example-dev"}
    assert verify_profile(kept, container).ok


@pytest.mark.parametrize("name", ["demo", "another-profile"])
def test_the_expiry_notice_of_a_session_fragment_names_the_profile_that_was_pushed(
    tmp_path: Path, name: str
) -> None:
    """The notice a shell prints past the expiry is a command that works as printed.

    `make push-creds` needs `PROFILE=<name>`, and the push is what knows which profile it wrote,
    so the notice in the fragment names that one and no other.
    """
    mac, values = a_mac()
    container = a_container(tmp_path, values)

    push_profile(profile_of(name=name), container, mac)

    session = container.read(f"{_STORE}/aws-export-example-dev.env")
    notices = [line for line in session.splitlines() if "notice:" in line]
    assert len(notices) == 1, notices
    assert f'refresh with: make push-creds PROFILE={name}"' in notices[0], notices[0]


def test_aws_config_is_the_rendered_text(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values)

    push_profile(profile_of(), container, mac)

    assert container.read(".aws/config") == golden("aws-config")
    assert container.mode(".aws/config") == 0o600

    report = push_profile(profile_of(_NO_AWS), container, mac)

    assert not container.path(".aws/config").exists(), "a profile with no AWS profiles has none"
    assert "aws config" in " ".join(report.removed)


def test_managed_settings_modes_survive_a_zero_umask_exec(tmp_path: Path) -> None:
    push = module("profile_push")
    mac, values = a_mac()
    container = a_container(tmp_path, values, umask="0000")
    profile = profile_of()

    push_profile(profile, container, mac)

    target = "/etc/claude-code/managed-settings.json"
    assert container.mode("/etc/claude-code") == 0o755
    assert container.mode(target) == 0o644
    template = push.load_provider_template(
        Path(__file__).parent / "data" / "profiles" / "templates", "anthropic-oauth"
    )
    assert container.read(target) == push.managed_settings_text(profile, template)
    writers = [call for call in container.calls if call.argv[3:5] == ("write", target)]
    assert len(writers) == 1 and writers[0].root, "the file is root's to write"
    assert container.mode(".git-credentials") == 0o600, "the zero umask widens nothing else"
    for folder in (".aws", ".config/git"):
        assert container.mode(folder) == 0o700, f"{folder} was made for a private file"
    assert container.mode(_STORE) == 0o700
    assert container.mode(f"{_STORE}/ZAI_API_KEY.env") == 0o600


def test_an_opencode_toggle_that_differs_from_the_container_is_reported_as_needing_a_rebuild(
    tmp_path: Path,
) -> None:
    mac, values = a_mac()
    container = a_container(
        tmp_path, values, environment={"ZAI_ENABLED": "0", "OPENROUTER_ENABLED": "0"}
    )
    profile = profile_of()
    assert profile_module().render_opencode_toggles(profile) == {
        "ZAI_ENABLED": "1",
        "OPENROUTER_ENABLED": "0",
    }

    report = push_profile(profile, container, mac)

    assert report.rebuild == (Entry("opencode", "ZAI_ENABLED"),)
    assert any("ZAI_ENABLED" in line and "rebuild" in line for line in report.lines())
    assert container.environment == {"ZAI_ENABLED": "0", "OPENROUTER_ENABLED": "0", **recorded()}
    written = "".join(call.stdin or "" for call in container.calls)
    assert "ZAI_ENABLED" not in written, "a push never writes a toggle"
    found = verify_profile(profile, container).findings
    assert [(item.item, "rebuild" in item.problem) for item in found] == [
        ("opencode ZAI_ENABLED", True)
    ]

    matching = a_container(
        tmp_path / "matching", values, environment={"ZAI_ENABLED": "1", "OPENROUTER_ENABLED": "0"}
    )
    assert push_profile(profile, matching, mac).rebuild == ()
    assert verify_profile(profile, matching).ok


def test_a_toggle_the_container_does_not_have_is_reported_too(tmp_path: Path) -> None:
    mac, values = a_mac()
    container = a_container(tmp_path, values, environment={})

    report = push_profile(profile_of(), container, mac)

    assert report.rebuild == (
        Entry("opencode", "OPENROUTER_ENABLED"),
        Entry("opencode", "ZAI_ENABLED"),
    )
