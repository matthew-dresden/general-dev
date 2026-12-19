"""`creds-init`: store the keychain secrets the selected profile declares, for `make creds-init`.

The profile's `secrets` section names each secret and where it lives in the keychain, and the push
reads each from there (`tests/test_profile_push_*.py`). `creds-init` is how an item gets there: it
probes each declared item, asks for the value of each that is missing, and stores it through the
`security -i` standard-input path, so the value is never on a command line. These cases run the
command in-process over a keychain and a prompt that are fakes (`tests/keychain_support.py`), for
the profile of the shared fixture, whose two secrets differ in what they say about themselves:

- `EXAMPLE_API_TOKEN` says only that it is from the keychain, so it has the default service,
  `devcontainer/<project>/<NAME>`, and the account is its own name;
- `ZAI_API_KEY` names a service and an account.

The AWS session the fixture exports is not a keychain item and is never asked for.
"""

from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest
from devcontainer_config import hostcreds
from devcontainer_config.repo import PROJECT_NAME
from gd_kit.profile import load_profile
from gitfixtures import import_cli, run_cli
from keychain_support import FakeKeychain, StubGetpass, seeded_value
from push_wire_support import ROOT, profile_on_disk

TOKEN = "EXAMPLE_API_TOKEN"
TOKEN_SERVICE = f"devcontainer/{PROJECT_NAME}/{TOKEN}"
ZAI = "ZAI_API_KEY"
ZAI_SERVICE = "example-service"
ZAI_ACCOUNT = "personal-user"


def run_creds_init(
    monkeypatch: pytest.MonkeyPatch,
    keychain: FakeKeychain,
    prompt: StubGetpass,
    *arguments: str,
    stdin: str | None = None,
) -> int:
    """`creds-init <arguments>` over the fakes, in the repository this suite runs in.

    The repository is not named for the project, so a service that came out of its folder name would
    not match the one the profile's push reads.
    """
    monkeypatch.setattr(hostcreds, "subprocess_runner", keychain)
    monkeypatch.setattr(import_cli(), "getpass", prompt)
    if stdin is not None:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    return run_cli(monkeypatch, ROOT, ["creds-init", *arguments])


def test_each_missing_secret_of_the_profile_is_asked_for_once_and_stored_on_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    token, zai = seeded_value(), seeded_value()
    prompt = StubGetpass([token, zai])

    code = run_creds_init(monkeypatch, keychain, prompt, "--profile-file", str(profile))

    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert "stored: EXAMPLE_API_TOKEN, ZAI_API_KEY" in captured.out
    assert keychain.items == {(TOKEN_SERVICE, TOKEN): token, (ZAI_SERVICE, ZAI_ACCOUNT): zai}
    assert len(prompt.prompts) == 2, "each missing item prompts exactly once"
    assert TOKEN in prompt.prompts[0] and TOKEN_SERVICE in prompt.prompts[0]
    assert ZAI in prompt.prompts[1] and ZAI_SERVICE in prompt.prompts[1]
    documents = [stdin or "" for _, stdin in keychain.stores()]
    assert [token in document for document in documents] == [True, False]
    assert [zai in document for document in documents] == [False, True]
    for value in (token, zai):
        assert value not in keychain.argv_text(), "a value never rides a command line"
        assert value not in captured.out + captured.err
        assert not [p for p in prompt.prompts if value in p]


def test_a_secret_already_in_the_keychain_is_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.items[(TOKEN_SERVICE, TOKEN)] = seeded_value()
    zai = seeded_value()
    prompt = StubGetpass([zai])

    code = run_creds_init(monkeypatch, keychain, prompt, "--profile-file", str(profile))

    out = capsys.readouterr().out
    assert code == 0
    assert "stored: ZAI_API_KEY" in out
    assert "already present: EXAMPLE_API_TOKEN" in out
    assert len(prompt.prompts) == 1 and ZAI in prompt.prompts[0]
    assert len(keychain.stores()) == 1


def test_nothing_but_the_keychain_is_asked_about_the_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The profile exports an AWS session, which resolves at push time and is not stored here: a
    probe of anything else would be a failure of the fake."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()

    code = run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass([seeded_value(), seeded_value()]),
        "--profile-file",
        str(profile),
    )

    assert code == 0
    assert {argv[0] for argv, _ in keychain.calls} == {"security"}


def test_what_is_stored_is_found_by_the_probe_the_push_makes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One builder makes the argv of the probe here and of the read at push time, so the two address
    the same item: after a run of `creds-init`, the push's read of each secret finds it."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass([seeded_value(), seeded_value()]),
        "--profile-file",
        str(profile),
    )

    specs = hostcreds.specs_from_profile(load_profile(profile), PROJECT_NAME)

    reads = [
        keychain(hostcreds.keychain_find_argv(spec), None)
        for spec in specs
        if spec.source == "keychain"
    ]
    assert [read.returncode for read in reads] == [0, 0]


def test_stdin_stores_one_named_secret_without_prompting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The one trailing newline is not part of the value. The other secret is present, so nothing
    prompts."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()
    prompt = StubGetpass()
    value = seeded_value()

    code = run_creds_init(
        monkeypatch,
        keychain,
        prompt,
        "--profile-file",
        str(profile),
        "--stdin",
        TOKEN,
        stdin=value + "\n",
    )

    assert code == 0, capsys.readouterr().err
    assert keychain.items[(TOKEN_SERVICE, TOKEN)] == value
    assert prompt.prompts == []


def test_stdin_naming_a_secret_the_profile_does_not_declare_is_a_usage_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()

    code = run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass(),
        "--profile-file",
        str(profile),
        "--stdin",
        "NOT_DECLARED",
        stdin="x\n",
    )

    err = capsys.readouterr().err
    assert code == 2
    assert "NOT_DECLARED" in err and "profile" in err
    assert keychain.calls == [], "nothing was probed or stored"


@pytest.mark.parametrize(("given", "named"), [("\n", "empty"), ("first\nsecond\n", "newline")])
def test_stdin_value_that_cannot_be_stored_is_refused_before_anything_is_stored(
    given: str,
    named: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An empty value is no credential, and a newline would split the `security -i` document and
    run the rest as a second command. Neither is echoed."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()

    code = run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass(),
        "--profile-file",
        str(profile),
        "--stdin",
        TOKEN,
        stdin=given,
    )

    err = capsys.readouterr().err
    assert code == 2
    assert TOKEN in err and named in err
    assert "first" not in err and "second" not in err
    assert keychain.stores() == []


def test_a_failed_store_reports_the_exit_status_and_never_what_security_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`security -i` can echo the tokens of the command, a fragment of the value among them."""
    profile = profile_on_disk(tmp_path)
    value = seeded_value()
    fragment = value[: len(value) // 2]

    class FailingStore(FakeKeychain):
        def _store(self, document: str) -> subprocess.CompletedProcess[str]:
            return subprocess.CompletedProcess(
                [], 45, stdout="", stderr=f"security: bad token {fragment}"
            )

    code = run_creds_init(
        monkeypatch,
        FailingStore(),
        StubGetpass(),
        "--profile-file",
        str(profile),
        "--stdin",
        TOKEN,
        stdin=value + "\n",
    )

    err = capsys.readouterr().err
    assert code == 1
    assert TOKEN in err and "45" in err and "security -i" in err
    assert fragment not in err and value not in err


def test_a_store_that_does_not_persist_fails_the_probe_that_follows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.persist = False

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass([seeded_value()]), "--profile-file", str(profile)
    )

    assert code == 1
    assert "probing" in capsys.readouterr().err


def test_creds_init_needs_the_profile_file_make_selected(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    keychain = FakeKeychain()

    code = run_creds_init(monkeypatch, keychain, StubGetpass())

    assert code == 2
    assert "--profile-file" in capsys.readouterr().err
    assert keychain.calls == []


def test_a_profile_that_is_not_valid_is_refused_before_the_keychain_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = profile_on_disk(tmp_path, (("schema",), 2))
    keychain = FakeKeychain()

    code = run_creds_init(monkeypatch, keychain, StubGetpass(), "--profile-file", str(profile))

    err = capsys.readouterr().err
    assert code == 1
    assert "schema" in err and "profile.json" in err
    assert keychain.calls == []


def test_a_profile_that_declares_no_secret_has_nothing_to_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = profile_on_disk(
        tmp_path, (("secrets",), {}), (("opencode", "providers"), []), (("aws", "export"), [])
    )
    keychain = FakeKeychain()

    code = run_creds_init(monkeypatch, keychain, StubGetpass(), "--profile-file", str(profile))

    assert code == 0
    assert "no keychain credentials named by the profile" in capsys.readouterr().out
    assert keychain.calls == []
