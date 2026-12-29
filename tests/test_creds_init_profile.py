"""`creds-init`: store the keychain secrets the selected profile declares, for `make
creds-init`.

The profile's `secrets` section names each secret and where it lives in the keychain,
and the push reads each from there (`tests/test_profile_push_*.py`). `creds-init` is how
an item gets there: it probes each declared item, asks for the value of each that is
missing, and stores it through the `security -i` standard-input path, so the value is
never on a command line. These cases run the command in-process over a keychain and a
prompt that are fakes (`tests/keychain_support.py`), for the profile of the shared
fixture, whose two secrets differ in what they say about themselves:

- `EXAMPLE_API_TOKEN` says only that it is from the keychain, so it has the default
  service, `devcontainer/<project>/<NAME>`, and the account is its own name;
- `ZAI_API_KEY` names a service and an account.

The AWS session the fixture exports is not a keychain item and is never asked for.
"""

from __future__ import annotations

import io
import shlex
import subprocess
from pathlib import Path

import pytest
from command_wait_support import COMMAND_TIMEOUT_VARIABLE, deadline_seconds
from devcontainer_config import hostcreds
from devcontainer_config.repo import PROJECT_NAME
from gd_kit.profile import load_profile
from gitfixtures import import_cli, run_cli
from keychain_support import (
    READ_REFUSED_MESSAGE,
    READ_REFUSED_STATUS,
    STORED_PASSWORDS,
    UPDATE_FLAG,
    FakeKeychain,
    StubGetpass,
    seeded_value,
)
from profile_ready_support import MacStubs
from push_wire_support import ROOT, profile_on_disk

API_KEY = "EXAMPLE_API_TOKEN"
TOKEN_SERVICE = f"devcontainer/{PROJECT_NAME}/{API_KEY}"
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

    The repository is not named for the project, so a service that came out of its
    folder name would not match the one the profile's push reads.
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
    assert keychain.items == {
        (TOKEN_SERVICE, API_KEY): token,
        (ZAI_SERVICE, ZAI_ACCOUNT): zai,
    }
    assert len(prompt.prompts) == 2, "each missing item prompts exactly once"
    assert API_KEY in prompt.prompts[0] and TOKEN_SERVICE in prompt.prompts[0]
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
    keychain.items[(TOKEN_SERVICE, API_KEY)] = seeded_value()
    zai = seeded_value()
    prompt = StubGetpass([zai])

    code = run_creds_init(monkeypatch, keychain, prompt, "--profile-file", str(profile))

    out = capsys.readouterr().out
    assert code == 0
    assert "stored: ZAI_API_KEY" in out
    assert "already present: EXAMPLE_API_TOKEN" in out
    assert len(prompt.prompts) == 1 and ZAI in prompt.prompts[0]
    assert len(keychain.stores()) == 1


def test_an_item_whose_password_is_empty_is_stored_over_and_not_refused_as_a_duplicate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The probe reads an empty password as missing, so `creds-init` goes on to store,
    and the item exists. `security add-generic-password` refuses an item that exists
    unless it is given `-U` (its man page: "Update item if it already exists (if
    omitted, the item cannot already exist)"), so a store without `-U` ends in the
    duplicate-item status. The push refuses an empty item and names `creds-init`, and
    `profile-validate` calls such an item not ready and names `creds-init`, so this is
    the one remedy a person is given for that state."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.items[(TOKEN_SERVICE, API_KEY)] = ""
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()
    value = seeded_value()
    prompt = StubGetpass([value])

    code = run_creds_init(monkeypatch, keychain, prompt, "--profile-file", str(profile))

    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert "stored: EXAMPLE_API_TOKEN" in captured.out
    assert "already present: ZAI_API_KEY" in captured.out
    assert keychain.items[(TOKEN_SERVICE, API_KEY)] == value
    assert len(prompt.prompts) == 1 and API_KEY in prompt.prompts[0]
    assert value not in captured.out + captured.err
    assert value not in keychain.argv_text(), "a value never rides a command line"


ONE_NEWLINE_RULE = pytest.mark.parametrize(
    ("stored", "resolves", "label"),
    STORED_PASSWORDS,
    ids=[label for _, _, label in STORED_PASSWORDS],
)


@ONE_NEWLINE_RULE
def test_creds_init_calls_an_item_present_exactly_when_the_push_resolves_it(
    tmp_path: Path, stored: str, resolves: bool, label: str
) -> None:
    """The probe and the push read an item by the one rule of the newline: what is left
    when exactly one trailing newline is removed. A probe with a rule of its own would
    leave a password the push refuses in place, or store over one it accepts."""
    cli = import_cli()
    profile = load_profile(profile_on_disk(tmp_path))
    [spec] = [
        spec
        for spec in hostcreds.specs_from_profile(profile, PROJECT_NAME)
        if spec.name == API_KEY
    ]
    keychain = FakeKeychain()
    keychain.items[(TOKEN_SERVICE, API_KEY)] = stored

    try:
        hostcreds.resolve_keychain(spec, keychain)
    except hostcreds.ResolutionError:
        pushed = False
    else:
        pushed = True
    found = cli._keychain_item(spec, keychain)

    assert pushed is resolves, f"the push's rule for {label} is the one this case pins"
    assert (found is cli._KeychainItem.PRESENT) is pushed


@ONE_NEWLINE_RULE
def test_stdin_calls_a_value_empty_exactly_when_the_push_would(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stored: str,
    resolves: bool,
    label: str,
) -> None:
    """A value piped in ends in the one newline of its line, which is removed by the
    rule that reads an item. What is left is empty exactly when an item that held it
    would be, so `--stdin` never stores what the push would refuse as empty, and never
    refuses as empty what it would accept."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()

    run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass(),
        "--profile-file",
        str(profile),
        "--stdin",
        API_KEY,
        stdin=stored + "\n",
    )

    err = capsys.readouterr().err
    assert (f"the value read on stdin for {API_KEY} is empty" in err) is (
        not resolves
    ), label


def test_nothing_but_the_keychain_is_asked_about_the_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The profile exports an AWS session, which resolves at push time and is not stored
    here: a probe of anything else would be a failure of the fake."""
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


def test_an_empty_answer_at_the_prompt_stores_nothing_and_says_which_secret_it_was(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Pressing Enter at the prompt is an ordinary thing to do. An empty item is no
    credential, and storing it would end in the less helpful "was stored, but probing it
    found no value"."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass([""]), "--profile-file", str(profile)
    )

    err = capsys.readouterr().err
    assert code == 1
    assert f"an empty value was given for {API_KEY}; nothing was stored" in err
    assert "probing" not in err
    assert keychain.stores() == []
    assert keychain.items == {}


@pytest.mark.parametrize(
    "value",
    [
        pytest.param('a\\"b c', id="backslash before a quote, and a space"),
        pytest.param("ends-in-a-backslash\\", id="backslash at the end"),
        pytest.param("two\\\\slashes", id="two backslashes"),
        pytest.param('say "hi" to  them', id="quotes and two spaces"),
    ],
)
def test_a_value_with_backslashes_quotes_and_spaces_is_stored_as_it_was_typed(
    value: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`security -i` splits its line itself, so the value is quoted with its backslashes
    and quotes escaped. The fake keychain reads the document the way a word reader does
    (`shlex`), so a value that is not escaped is cut short, or does not parse at all,
    and does not come back as typed. The real reader is not run here: nothing in this
    suite may reach the keychain."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass([value]), "--profile-file", str(profile)
    )

    assert code == 0, capsys.readouterr().err
    assert keychain.items[(TOKEN_SERVICE, API_KEY)] == value


@pytest.mark.parametrize(
    "line_break",
    [pytest.param("\r", id="carriage return"), pytest.param("\n", id="line feed")],
)
def test_an_answer_at_the_prompt_with_a_line_break_is_refused_and_nothing_is_stored(
    line_break: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`getpass` hands back a carriage return that arrives on a piped input, so that
    half of the check is reachable. It cuts a line feed off at the line, so that half is
    a second guard that only a stand-in for `getpass` can reach: the two are one
    condition, shared with the `--stdin` path, and are kept together. A line break would
    split the `security -i` document, and the rest of the answer would run as a second
    command."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    before, after = seeded_value(), seeded_value()

    code = run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass([before + line_break + after]),
        "--profile-file",
        str(profile),
    )

    err = capsys.readouterr().err
    assert code == 1
    assert (
        API_KEY in err
        and "newline or carriage return" in err
        and "nothing was stored" in err
    )
    assert before not in err and after not in err
    assert keychain.stores() == []


def test_what_is_stored_is_found_by_the_probe_the_push_makes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One builder makes the argv of the probe here and of the read at push time, so the
    two address the same item: after a run of `creds-init`, the push's read of each
    secret finds it."""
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
    """The one trailing newline is not part of the value. The other secret is present,
    so nothing prompts."""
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
        API_KEY,
        stdin=value + "\n",
    )

    assert code == 0, capsys.readouterr().err
    assert keychain.items[(TOKEN_SERVICE, API_KEY)] == value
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


@pytest.mark.parametrize(
    ("given", "named"), [("\n", "empty"), ("first\nsecond\n", "newline")]
)
def test_stdin_value_that_cannot_be_stored_is_refused_before_anything_is_stored(
    given: str,
    named: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An empty value is no credential, and a newline would split the `security -i`
    document and run the rest as a second command. Neither is echoed."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()

    code = run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass(),
        "--profile-file",
        str(profile),
        "--stdin",
        API_KEY,
        stdin=given,
    )

    err = capsys.readouterr().err
    assert code == 2
    assert API_KEY in err and named in err
    assert "first" not in err and "second" not in err
    assert keychain.stores() == []


def test_a_failed_store_reports_the_exit_status_and_never_what_security_printed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """`security -i` can echo the tokens of the command, a fragment of the value among
    them."""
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
        API_KEY,
        stdin=value + "\n",
    )

    err = capsys.readouterr().err
    assert code == 1
    assert API_KEY in err and "45" in err and "security -i" in err
    assert fragment not in err and value not in err


def test_a_store_that_does_not_persist_fails_the_probe_that_follows_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.persist = False

    code = run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass([seeded_value()]),
        "--profile-file",
        str(profile),
    )

    assert code == 1
    assert "probing" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# D32. the probe has three answers, and the update flag follows only one of them
# ---------------------------------------------------------------------------


def test_a_read_the_keychain_refuses_stops_the_run_and_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A locked keychain, or an access prompt that was denied, makes the read fail for
    an item that is there and holds a password. Reading that as "missing" would prompt
    for a value and, with the update flag, replace the password with it."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    good = seeded_value()
    keychain.items[(TOKEN_SERVICE, API_KEY)] = good
    keychain.read_fails[TOKEN_SERVICE] = READ_REFUSED_STATUS

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass(), "--profile-file", str(profile)
    )

    captured = capsys.readouterr()
    assert code == 1
    assert (
        f"reading {API_KEY} from the keychain failed (status {READ_REFUSED_STATUS})"
        in captured.err
    )
    assert f"make creds-init PROFILE={load_profile(profile).name}" in captured.err
    assert READ_REFUSED_MESSAGE not in captured.out + captured.err, (
        "what security printed is not"
    )
    assert good not in captured.out + captured.err
    assert keychain.stores() == [], (
        "nothing is stored over an item that could not be read"
    )
    assert keychain.items[(TOKEN_SERVICE, API_KEY)] == good


def test_a_read_nobody_answers_ends_the_run_naming_the_command_and_stores_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """An access prompt that nobody answers holds the read for as long as the runner
    waits, and the runner's deadline ends it. This runs the production runner over a
    stand-in `security` that never answers (`tests/profile_ready_support.py`), since
    the deadline is the runner's."""
    profile = profile_on_disk(tmp_path)
    stubs = MacStubs(tmp_path)
    stubs.keychain_never_answers(TOKEN_SERVICE, None)
    good = seeded_value()
    stubs.keychain_has(ZAI_SERVICE, ZAI_ACCOUNT, good)
    seconds = stubs.on_path(monkeypatch, deadline=deadline_seconds())
    prompt = StubGetpass()
    monkeypatch.setattr(import_cli(), "getpass", prompt)

    code = run_cli(monkeypatch, ROOT, ["creds-init", "--profile-file", str(profile)])

    captured = capsys.readouterr()
    assert code == 1
    assert (
        shlex.join(("security", "find-generic-password", "-w", "-s", TOKEN_SERVICE))
        in captured.err
    ), "the command that did not answer"
    assert f"within {seconds:g} seconds" in captured.err
    assert COMMAND_TIMEOUT_VARIABLE in captured.err, "how to wait longer"
    assert good not in captured.out + captured.err + stubs.argv_text()
    assert prompt.prompts == [], "no value is asked for over an item nobody read"
    assert [call.argv[0] for call in stubs.calls("security")] == [
        "find-generic-password"
    ], "the read is the only thing asked of the keychain: nothing is stored"


def test_a_read_that_is_refused_after_a_store_says_the_value_was_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The keychain can lock, or an access prompt be denied, between a store and the
    read that checks it. The value is then in the keychain, and a message that says
    nothing was stored makes a person enter it again. The run says what happened and
    what to do, and the command it names reads the item as present."""
    profile = profile_on_disk(tmp_path)
    name = load_profile(profile).name
    keychain = FakeKeychain()
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()
    keychain.read_fails_after_a_store[TOKEN_SERVICE] = READ_REFUSED_STATUS
    value = seeded_value()

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass([value]), "--profile-file", str(profile)
    )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.startswith(f"ERROR: {API_KEY} was stored, but reading it back")
    assert f"(status {READ_REFUSED_STATUS})" in captured.err
    assert "nothing was stored" not in captured.err
    assert "Unlock the keychain or allow the access" in captured.err
    assert f"re-run 'make creds-init PROFILE={name}'" in captured.err
    assert READ_REFUSED_MESSAGE not in captured.out + captured.err, (
        "what security printed is not"
    )
    assert value not in captured.out + captured.err
    assert keychain.items[(TOKEN_SERVICE, API_KEY)] == value, (
        "the value is in the keychain"
    )

    keychain.read_fails_after_a_store.clear()
    again = run_creds_init(
        monkeypatch, keychain, StubGetpass(), "--profile-file", str(profile)
    )

    rerun = capsys.readouterr()
    assert again == 0, rerun.err
    assert f"already present: {API_KEY}, {ZAI}" in rerun.out
    assert len(keychain.stores()) == 1, (
        "the re-run read the item as present and stored nothing"
    )


@pytest.mark.parametrize(
    ("held", "updates"),
    [(None, False), ("", True)],
    ids=[
        "an item that is missing is added",
        "an item with an empty password is updated",
    ],
)
def test_the_update_flag_is_given_for_an_empty_password_and_for_nothing_else(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    held: str | None,
    updates: bool,
) -> None:
    """Status 44 says the item is not there, so there is nothing to update; an item that
    is there with no password is what the flag is for."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    if held is not None:
        keychain.items[(TOKEN_SERVICE, API_KEY)] = held
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()

    code = run_creds_init(
        monkeypatch,
        keychain,
        StubGetpass([seeded_value()]),
        "--profile-file",
        str(profile),
    )

    assert code == 0, capsys.readouterr().err
    stores = keychain.stores()
    assert len(stores) == 1
    assert (UPDATE_FLAG in shlex.split(stores[0][1] or "")) is updates


# ---------------------------------------------------------------------------
# an empty item under another account is not the one the store updates
# ---------------------------------------------------------------------------


def test_an_empty_item_under_another_account_is_named_with_the_command_that_removes_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The probe finds an item by its service when the profile names no account, and the
    store writes the secret's own name as the account. An empty item under any other
    account is found, and `-U` does not reach it: it adds a second item, and a read by
    service may answer with the empty one. The run says what is in the way and the
    command that removes it, and does not call the secret stored."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.items[(TOKEN_SERVICE, "somebody-else")] = ""
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()
    value = seeded_value()

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass([value]), "--profile-file", str(profile)
    )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.err.splitlines()[0] == (
        f"ERROR: {API_KEY} was stored, but the keychain still answers with an empty "
        "password"
    ), "the first line says the secret was stored, which the documents quote"
    assert "another account" in captured.err
    assert (
        f"security delete-generic-password -s {TOKEN_SERVICE} -a <that account>"
        in captured.err
    )
    assert f"make creds-init PROFILE={load_profile(profile).name}" in captured.err
    assert "stored:" not in captured.out
    assert value not in captured.out + captured.err


def test_read_that_answers_with_new_item_reports_secret_stored_and_leaves_the_empty_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The read asks by service alone, and the keychain holds two items of that service
    after the store. When the read returns the one just stored, nothing tells the run
    about the other, so the documents say the advice about another account is given only
    when the read finds the empty one."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.newest_first = True
    keychain.items[(TOKEN_SERVICE, "somebody-else")] = ""
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()
    value = seeded_value()

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass([value]), "--profile-file", str(profile)
    )

    captured = capsys.readouterr()
    assert code == 0, captured.err
    assert f"stored: {API_KEY}" in captured.out
    assert "another account" not in captured.out + captured.err
    assert keychain.items[(TOKEN_SERVICE, "somebody-else")] == "", (
        "the empty item is still there"
    )
    assert keychain.items[(TOKEN_SERVICE, API_KEY)] == value


def test_a_secret_stored_before_a_refused_read_stays_stored(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The run stores each missing secret as it goes, so a read that is refused later
    stops it with the earlier secret stored, and nothing stored over the item that could
    not be read."""
    profile = profile_on_disk(tmp_path)
    keychain = FakeKeychain()
    keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] = seeded_value()
    keychain.read_fails[ZAI_SERVICE] = READ_REFUSED_STATUS
    held = keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)]
    value = seeded_value()

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass([value]), "--profile-file", str(profile)
    )

    captured = capsys.readouterr()
    assert code == 1
    assert (
        f"reading {ZAI} from the keychain failed (status {READ_REFUSED_STATUS})"
        in captured.err
    )
    assert keychain.items[(TOKEN_SERVICE, API_KEY)] == value, (
        "the secret before it stays stored"
    )
    assert keychain.items[(ZAI_SERVICE, ZAI_ACCOUNT)] == held
    assert len(keychain.stores()) == 1, (
        "nothing was stored over the item that could not be read"
    )
    assert "stored:" not in captured.out, (
        "the summary is printed when the run ends well"
    )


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

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass(), "--profile-file", str(profile)
    )

    err = capsys.readouterr().err
    assert code == 1
    assert "schema" in err and "profile.json" in err
    assert keychain.calls == []


def test_a_profile_that_declares_no_secret_has_nothing_to_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    profile = profile_on_disk(tmp_path, (("secrets",), {}), (("aws", "export"), []))
    keychain = FakeKeychain()

    code = run_creds_init(
        monkeypatch, keychain, StubGetpass(), "--profile-file", str(profile)
    )

    assert code == 0
    assert "no keychain credentials named by the profile" in capsys.readouterr().out
    assert keychain.calls == []
