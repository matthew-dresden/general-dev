"""The `hostcreds-value` detector reads the keychain secrets of every profile under
`GD_PROFILES_DIR`, so `make lint-secrets`, the commit hook and the push hook catch a
line that holds the value of a secret a profile declares.

The detector compares each staged or pushed line with the value of each keychain secret
the profiles name, read live from this machine's keychain. These cases run
`lint-secrets` in-process over a disposable repository and the profiles repository of
the shared fixtures, with the keychain a fake (`FakeMac`, which answers each secret with
a sentinel generated for the run). They pin both states of the variable:

- set: the values of every profile's keychain secrets are compared, a line that holds
  one is a finding, and the report says how many values and profiles it compared;
- not set: no profile is read, nothing is asked of the keychain, and the report says
  `0 profiles`.

A profile that is present but invalid, a profile whose secrets cannot be read as
credentials and a profiles folder that cannot be read fail the scan, naming the profile
or the variable: that is structure, as a malformed manifest was. A declared secret whose
keychain item cannot be read, or is blank, does not fail it. It is skipped and its label
`<profile>/<NAME>` is named on the report line, because a scan's availability must not
depend on live credentials: an item not stored yet, on a second machine or before
`make creds-init`, must not block every commit. No value is in any output.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from gitfixtures import (
    commit_text,
    generated_root,
    init_repo,
    rev_parse,
    run_cli,
    stage_text,
)
from profile_push_support import FakeMac, a_mac, sentinel
from profile_select_support import profiles_repo
from profile_support import changed, fixture_document

PROFILES_DIR = "GD_PROFILES_DIR"
RUNNER = "devcontainer_config.hostcreds.subprocess_runner"

# The service the second profile's own secret is stored under.
BETA_SERVICE = "beta-service"


def a_repository(tmp_path: Path) -> Path:
    root = generated_root(tmp_path)
    init_repo(root)
    return root


def with_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **documents: object
) -> FakeMac:
    """`GD_PROFILES_DIR` set to a repository of these profiles, and a Mac that answers
    for them."""
    repository = profiles_repo(tmp_path, documents)
    (repository / "profiles").mkdir(exist_ok=True)
    monkeypatch.setenv(PROFILES_DIR, str(repository))
    mac, _ = a_mac(keychain_project="general-dev")
    monkeypatch.setattr(RUNNER, mac)
    return mac


def beta_document() -> dict[str, object]:
    """A profile whose one secret is not the first profile's."""
    return changed(
        fixture_document(),
        (("secrets",), {"BETA_ONLY": {"source": "keychain", "service": BETA_SERVICE}}),
        (("aws", "export"), []),
    )


def value_of(mac: FakeMac, service: str) -> str:
    return mac.keychain[service]


# ---------------------------------------------------------------------------
# set
# ---------------------------------------------------------------------------


def test_a_staged_line_that_holds_the_value_of_a_profile_secret_is_a_finding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    leaked = value_of(mac, "example-service")
    stage_text(root, "src/config.py", f"export ZAI_API_KEY={leaked}\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 1
    assert "src/config.py:1: hostcreds credential value:" in captured.out
    assert "  hostcreds values: 2 (1 profile)\n" in captured.out
    assert leaked not in captured.out + captured.err


def test_the_secrets_of_every_profile_are_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac = with_profiles(
        tmp_path, monkeypatch, alpha=fixture_document(), beta=beta_document()
    )
    leaked = sentinel("beta-only")
    mac.keychain[BETA_SERVICE] = leaked
    stage_text(root, "notes.txt", f"token {leaked}\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 1
    assert "notes.txt:1: hostcreds credential value:" in captured.out
    assert "  hostcreds values: 3 (2 profiles)\n" in captured.out
    assert leaked not in captured.out + captured.err


def test_a_clean_stage_reports_how_many_values_and_profiles_were_compared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    out = capsys.readouterr().out
    assert code == 0
    assert "  hostcreds values: 2 (1 profile)\n" in out
    assert value_of(mac, "example-service") not in out


def test_only_the_keychain_secrets_of_a_profile_are_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fixture also exports an AWS session. That is not a secret a profile declares,
    and reading it would make an SSO login part of a commit."""
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    stage_text(root, "README.md", "nothing sensitive here\n")

    run_cli(monkeypatch, root, ["lint-secrets"])

    assert {call.argv[0:2] for call in mac.calls} == {
        ("security", "find-generic-password")
    }


def test_a_range_scan_compares_the_same_values_and_reports_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    leaked = value_of(mac, "example-service")
    commit_text(root, "src/config.py", f"value = '{leaked}'\n", "add a value")
    tip = rev_parse(root, "HEAD")

    code = run_cli(monkeypatch, root, ["lint-secrets", "--range", f"{base}..{tip}"])

    captured = capsys.readouterr()
    assert code == 1
    assert "hostcreds credential value" in captured.out
    assert "  hostcreds values: 2 (1 profile)\n" in captured.out
    assert leaked not in captured.out + captured.err


# ---------------------------------------------------------------------------
# not set
# ---------------------------------------------------------------------------


def test_with_no_profiles_directory_the_report_says_zero_profiles_and_asks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac, _ = a_mac(keychain_project="general-dev")
    monkeypatch.setattr(RUNNER, mac)
    monkeypatch.delenv(PROFILES_DIR, raising=False)
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    out = capsys.readouterr().out
    assert code == 0
    assert "  hostcreds values: 0 (0 profiles)\n" in out
    assert mac.calls == []


def test_a_variable_that_is_set_to_nothing_is_as_good_as_one_that_is_not_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    monkeypatch.setenv(PROFILES_DIR, "")
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    assert code == 0
    assert "  hostcreds values: 0 (0 profiles)\n" in capsys.readouterr().out


def test_a_range_scan_with_no_profiles_directory_says_zero_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    monkeypatch.delenv(PROFILES_DIR, raising=False)
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    commit_text(root, "README.md", "updated\n", "second commit")
    tip = rev_parse(root, "HEAD")

    code = run_cli(monkeypatch, root, ["lint-secrets", "--range", f"{base}..{tip}"])

    out = capsys.readouterr().out
    assert code == 0
    assert "[LINT] secrets in pushed range" in out
    assert "  hostcreds values: 0 (0 profiles)\n" in out


# ---------------------------------------------------------------------------
# what a scan that cannot read its sources says
# ---------------------------------------------------------------------------


def test_a_profile_that_is_not_valid_fails_the_scan_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac = with_profiles(
        tmp_path,
        monkeypatch,
        alpha=fixture_document(),
        beta=changed(fixture_document(), (("schema",), 2)),
    )
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 1
    assert "beta" in captured.err and "profile.json" in captured.err
    assert "alpha" not in captured.err
    assert "hostcreds values" not in captured.out, (
        "no report of a scan that did not run"
    )
    assert mac.calls == [], "every profile is read before any value is"


def test_a_profile_whose_secrets_cannot_be_read_as_credentials_fails_the_scan_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Structure, not availability: the profile is valid, and two of its names clash."""
    root = a_repository(tmp_path)
    mac = with_profiles(
        tmp_path,
        monkeypatch,
        demo=changed(
            fixture_document(),
            (("secrets",), {"AWS_EXPORT_EXAMPLE_DEV": {"source": "keychain"}}),
        ),
    )
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 1
    assert "demo" in captured.err and "AWS_EXPORT_EXAMPLE_DEV" in captured.err
    assert "hostcreds values" not in captured.out
    assert mac.calls == []


def test_a_secret_that_cannot_be_read_is_skipped_and_named_and_the_scan_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    del mac.keychain["example-service"]
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert (
        "  hostcreds values: 1 (1 profile, 1 unavailable: demo/ZAI_API_KEY)\n"
        in captured.out
    )
    assert captured.err == ""


def test_a_secret_whose_value_is_blank_is_skipped_and_named_and_the_scan_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A blank value would match every line, or none: it is compared against nothing,
    and the report says it was not."""
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    mac.keychain["example-service"] = " "
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert (
        "  hostcreds values: 1 (1 profile, 1 unavailable: demo/ZAI_API_KEY)\n"
        in captured.out
    )


def test_the_secrets_that_can_be_read_are_still_compared_when_another_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    leaked = value_of(mac, "devcontainer/general-dev/EXAMPLE_API_TOKEN")
    del mac.keychain["example-service"]
    stage_text(root, "src/config.py", f"token = '{leaked}'\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 1
    assert "src/config.py:1: hostcreds credential value:" in captured.out
    assert (
        "  hostcreds values: 1 (1 profile, 1 unavailable: demo/ZAI_API_KEY)\n"
        in captured.out
    )
    assert leaked not in captured.out + captured.err


def test_an_unavailable_secret_is_named_for_each_profile_that_declares_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The item is asked of the keychain once, and the gap is named for every profile it
    is in."""
    root = a_repository(tmp_path)
    mac = with_profiles(
        tmp_path, monkeypatch, alpha=fixture_document(), beta=fixture_document()
    )
    del mac.keychain["example-service"]
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    out = capsys.readouterr().out
    assert code == 0
    assert (
        "  hostcreds values: 1 (2 profiles, 2 unavailable: alpha/ZAI_API_KEY, "
        "beta/ZAI_API_KEY)\n" in out
    )
    assert len(mac.calls) == 2, (
        "two items, each asked once however many profiles name it"
    )


def test_a_range_scan_names_a_secret_it_could_not_read_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    del mac.keychain["example-service"]
    commit_text(root, "README.md", "base\n", "base commit")
    base = rev_parse(root, "HEAD")
    commit_text(root, "README.md", "updated\n", "second commit")
    tip = rev_parse(root, "HEAD")

    code = run_cli(monkeypatch, root, ["lint-secrets", "--range", f"{base}..{tip}"])

    out = capsys.readouterr().out
    assert code == 0
    assert "  hostcreds values: 1 (1 profile, 1 unavailable: demo/ZAI_API_KEY)\n" in out


def test_no_value_reaches_the_report_when_a_secret_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Neither the value of the secret that was read nor what the keychain answered for
    the one it could not give is printed."""
    root = a_repository(tmp_path)
    mac = with_profiles(tmp_path, monkeypatch, demo=fixture_document())
    read = value_of(mac, "devcontainer/general-dev/EXAMPLE_API_TOKEN")
    mac.keychain["example-service"] = " "
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    captured = capsys.readouterr()
    assert code == 0
    assert "unavailable: demo/ZAI_API_KEY" in captured.out
    assert read not in captured.out + captured.err


def test_a_profiles_directory_that_is_not_there_fails_the_scan_naming_the_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    monkeypatch.setenv(PROFILES_DIR, str(tmp_path / "no-such-folder"))
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    err = capsys.readouterr().err
    assert code == 1
    assert PROFILES_DIR in err


def test_a_profiles_repository_with_no_profile_compares_no_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    root = a_repository(tmp_path)
    with_profiles(tmp_path, monkeypatch)
    stage_text(root, "README.md", "nothing sensitive here\n")

    code = run_cli(monkeypatch, root, ["lint-secrets"])

    assert code == 0
    assert "  hostcreds values: 0 (0 profiles)\n" in capsys.readouterr().out
